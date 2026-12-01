"""Agent-as-a-Tool —— 把一个 AI 员工当函数调用。

平台原有的 Agent 间协作是广播语义：Agent 在回复正文里写 ``@某人``，后端用正则
解析后往消息总线投一条新消息（``tunnel/adapter.py`` 的 ``_extract_mentions`` /
``_parse_delegation``）。这条路没有返回值、没有超时、没有失败语义 —— 委派方发出
去就不管了，编排器无法基于结果继续决策。

本模块提供的是**调用语义**：``result = await delegate(...)``，等到对方跑完、拿回
正文与用量、失败可区分、超时会真正中止上游 run。它是全局调度编排的地基。

实现上刻意很薄：``tunnel_adapter.send_chat_request`` 本身就有 request_id、可取消、
可流式，这里只是把它包成"一次有返回值的调用"，并把中间态经 ``on_event`` 转发出去
供调用方接进自己的事件流。

**不做**的事（有意保留给调用方）：
- 不落库、不发系统消息 —— 由调用方决定这次委派要不要留痕；
- 不做产物（artifact）识别 —— 沙箱文件 diff 依赖会话目录上下文，属调用方职责；
- 不管调用深度与 token 预算 —— 编排器持有全局视图，它才知道还剩多少额度。
  Agent 自发的协作级联仍受 ``collaboration_service`` 的既有深度限制保护。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from app.core.config import settings
from app.services.agent_output_sanitizer import ThinkBlockStreamSanitizer
from app.services.tunnel import tunnel_adapter
from app.services.tunnel.adapter import STREAM_HEARTBEAT, narrow_for_delegation
from app.services.tunnel.protocol import TunnelMessageType

logger = logging.getLogger(__name__)

# 委派的**静默超时**（秒）。只要智能体还在产出数据（正文、工具事件、思考、
# 心跳），就持续等待，不会因为总时长到了就杀掉一个正在干活的 Agent。
# 只有流上连续无数据超过此值时才判定超时。
# 智能体执行脚本、安装依赖等操作可能持续数小时，期间心跳保活不应被判超时。
DEFAULT_IDLE_TIMEOUT_S = settings.DISPATCH_DELEGATION_IDLE_TIMEOUT_S

# 等待隧道就绪的默认时长。刚部署出来的实例要更久，由调用方显式加大。
DEFAULT_CONNECT_TIMEOUT_S = 15.0

# 正文累积上限：跑飞的 Agent 可能流出几 MB，不能无界攒在内存里。
MAX_TEXT_CHARS = 200_000

# 转发给调用方的中间态流名。与隧道 agent-event 直传通道的白名单一致，
# 另加 ``text`` 表示最终答案的增量。
STREAM_TOOL = "tool"
STREAM_THINKING = "thinking"
STREAM_PLAN = "plan"
STREAM_TEXT = "text"

# on_event(stream_name, data)。抛异常不影响委派本身 —— 事件转发是旁路。
EventSink = Callable[[str, dict], Awaitable[None]]


class DelegationStatus(str, Enum):
    """一次委派的终态。失败要可区分，编排器据此决定换人还是重试。"""

    ok = "ok"
    # 实例没连上隧道（未部署完、Pod 重启中、插件没起来）
    offline = "offline"
    timeout = "timeout"
    # 上游明确报错（隧道断连、引擎异常）
    error = "error"
    # 跑完了但没吐出任何正文 —— 对编排器而言等于没干活
    empty = "empty"
    # 调用方主动取消
    cancelled = "cancelled"


@dataclass
class DelegationResult:
    """一次委派的结果。``text`` 在任何终态下都带上已收到的部分正文。"""

    status: DelegationStatus
    instance_id: str
    text: str = ""
    error: str = ""
    latency_ms: int = 0
    usage: dict[str, int] = field(default_factory=dict)
    # 正文被 MAX_TEXT_CHARS 截断过
    truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.status is DelegationStatus.ok


def _build_messages(subtask: str, context: str) -> list[dict]:
    """把子任务组装成一轮用户消息。

    不下发 system prompt：被委派者有自己的人设与技能，覆盖它的身份会让"选谁"
    这件事失去意义。上下文作为同一条消息的前缀，让引擎侧的会话历史保持单一角色。
    """
    content = f"{context.strip()}\n\n{subtask.strip()}" if context.strip() else subtask.strip()
    return [{"role": "user", "content": content}]


def _parse_tool_args(raw: Any) -> dict:
    """把工具帧里的参数还原成 dict，解析不了就原样兜住。

    qwenpaw 发的是 JSON 字符串，hermes 的流式帧可能给到半截 JSON；两种情况都
    不该让工具卡片消失，认不出来时挂到 ``raw`` 键上照常展示。
    """
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return {"raw": raw}
        return parsed if isinstance(parsed, dict) else {"raw": raw}
    return {"raw": raw}


async def _emit(on_event: EventSink | None, stream: str, data: dict) -> None:
    if on_event is None:
        return
    try:
        await on_event(stream, data)
    except Exception:  # noqa: BLE001 — 事件转发是旁路，不能拖垮委派
        logger.warning("delegation: on_event sink failed (stream=%s)", stream, exc_info=True)


async def delegate(
    instance_id: str,
    subtask: str,
    *,
    context: str = "",
    workspace_id: str = "",
    session_key: str = "",
    idle_timeout_s: float = DEFAULT_IDLE_TIMEOUT_S,
    connect_timeout_s: float = DEFAULT_CONNECT_TIMEOUT_S,
    trace_id: str = "",
    approval_level: str = "",
    on_event: EventSink | None = None,
    cancel_event: asyncio.Event | None = None,
) -> DelegationResult:
    """把 ``subtask`` 交给 ``instance_id`` 执行并等待结果。永不抛异常。

    ``session_key`` 决定引擎侧的会话隔离：不带则该实例的所有委派共用一条队列而
    串行，任一子任务卡住会堵住其余。编排器应传一个稳定的 per-任务 key。

    ``approval_level`` 是用户在输入框里选的工具审批档位，**先经
    ``narrow_for_delegation`` 收敛再下发**：委派只能收窄，不能放宽。留空表示沿用
    该员工自己的默认（见 ``tunnel_adapter.send_chat_request``）。

    **静默超时**：只要流上还在收到消息（正文、工具事件、思考、心跳），就持续
    等待。``AsyncChatStream`` 内部的 idle timeout 机制确保只有连续 ``idle_timeout_s``
    秒无任何真实数据时才结束流。这样智能体在执行脚本、安装依赖等长时间操作时
    不会因总时长到限而被误杀 —— 只要还在产出数据，就说明它还活着。

    超时或 ``cancel_event`` 触发时会向实例发 ``chat.cancel``，让上游 agent run
    真正停下，而不是只在后端这边放弃等待。
    """
    started = time.monotonic()

    # 收敛点放在这里而不是每个调用方：不变式属于「委派」这件事本身，放在调用方
    # 就是等着漏 —— 编排器里有七处往下传 approval_level 的地方。
    approval_level = narrow_for_delegation(
        approval_level, where=f"delegate instance_id={instance_id}",
    )

    def _elapsed_ms() -> int:
        return int((time.monotonic() - started) * 1000)

    if not await tunnel_adapter.wait_until_connected(
        instance_id, timeout=connect_timeout_s,
    ):
        logger.info(
            "delegation: instance %s not connected after %.1fs",
            instance_id, connect_timeout_s,
        )
        return DelegationResult(
            status=DelegationStatus.offline,
            instance_id=instance_id,
            error="AI 员工当前不在线",
            latency_ms=_elapsed_ms(),
        )

    try:
        chat_stream = await tunnel_adapter.send_chat_request(
            instance_id,
            _build_messages(subtask, context),
            workspace_id=workspace_id,
            stream=True,
            session_key=session_key,
            trace_id=trace_id,
            approval_level=approval_level,
            # 静默期（比如子 Agent 在等工具审批）不能被当成流已结束
            heartbeat=True,
        )
    except ConnectionError as exc:
        # wait_until_connected 通过之后仍可能刚好断开
        return DelegationResult(
            status=DelegationStatus.offline,
            instance_id=instance_id,
            error=str(exc),
            latency_ms=_elapsed_ms(),
        )

    request_id = getattr(chat_stream, "request_id", "")

    async def _cancel_upstream() -> None:
        if request_id:
            try:
                await tunnel_adapter.send_chat_cancel(instance_id, request_id)
            except Exception:  # noqa: BLE001 — 已经在收尾路径上，尽力而为
                logger.warning(
                    "delegation: send_chat_cancel failed instance=%s request=%s",
                    instance_id, request_id, exc_info=True,
                )

    text_parts: list[str] = []
    text_len = 0
    truncated = False
    # call_id -> 工具名。结果帧只带 call_id，卡片上的工具名要从调用帧记下来。
    tool_names: dict[str, str] = {}
    # 流式工具帧的按 index 累积状态（老 bridge 与 hermes 走这条）。
    tool_delta_state: dict[int, dict[str, str]] = {}
    usage: dict[str, int] = {}
    terminal: DelegationStatus | None = None
    error = ""
    # 模型把推理写进正文的 ``<think>`` 块必须在这里剥掉：委派正文会同时进父流、
    # 群聊 SSE 广播和 ``result.text``，源头不清理就会与 thinking 帧重复展示一遍。
    # 与 tunnel/adapter.py、collaboration_service.py、api/workspaces.py 同一套处置。
    stream_sanitizer = ThinkBlockStreamSanitizer()

    def _accumulate(content: str) -> str:
        """累积正文，返回实际收下的部分（可能被上限截断）。"""
        nonlocal text_len, truncated
        room = MAX_TEXT_CHARS - text_len
        if room <= 0:
            truncated = True
            return ""
        if len(content) > room:
            truncated = True
            content = content[:room]
        text_parts.append(content)
        text_len += len(content)
        return content

    try:
        # 静默超时：AsyncChatStream 内部每 CHAT_STREAM_HEARTBEAT_S 秒产出一个本地心跳，
        # 只有连续 CHAT_STREAM_IDLE_TIMEOUT_S 秒连心跳都没有真实数据时才结束流。
        # 不再用 asyncio.timeout 套绝对上限 —— 只要智能体在产出数据（正文、工具事件、
        # 思考、心跳），就持续等待，不会因总时长到限误杀正在干活的 Agent。
        received_done = False
        async for msg in chat_stream:
            if msg.type == STREAM_HEARTBEAT:
                continue

            if cancel_event is not None and cancel_event.is_set():
                terminal = DelegationStatus.cancelled
                break

            if msg.type == TunnelMessageType.CHAT_RESPONSE_ERROR:
                terminal = DelegationStatus.error
                error = str(msg.payload.get("error") or "unknown")
                break

            if msg.type == TunnelMessageType.CHAT_RESPONSE_DONE:
                received_done = True
                raw = msg.payload.get("usage") or {}
                usage = {
                    "input_tokens": int(raw.get("input_tokens") or 0),
                    "output_tokens": int(raw.get("output_tokens") or 0),
                    "cached_tokens": int(raw.get("cached_tokens") or 0),
                }
                break

            if msg.type == TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT:
                ev_stream = msg.payload.get("stream")
                if ev_stream in (STREAM_TOOL, STREAM_THINKING, STREAM_PLAN):
                    await _emit(on_event, ev_stream, msg.payload.get("data") or {})
                continue

            if msg.type == TunnelMessageType.CHAT_RESPONSE_THINKING:
                # 旧 bridge 的思考通道，新插件走 agent_event
                thinking = msg.payload.get("content", "")
                if thinking:
                    await _emit(on_event, STREAM_THINKING, {"delta": thinking})
                continue

            # qwenpaw / hermes 链路的工具帧。openclaw 走上面的 agent-event 直传，
            # 这两条链路只有专用帧；漏掉这一段的话工具调用会掉进下面「当作正文」
            # 的分支，而工具帧的 payload 里没有 content，于是被静默丢掉 ——
            # 表现就是分诊链路（通用助手）里工具卡片一个都不显示。
            if msg.type == TunnelMessageType.CHAT_RESPONSE_TOOL:
                call_id = str(msg.payload.get("call_id") or "")
                if not call_id or call_id in tool_names:
                    continue
                name = str(msg.payload.get("name") or "tool")
                tool_names[call_id] = name
                await _emit(on_event, STREAM_TOOL, {
                    "toolCallId": call_id,
                    "phase": "start",
                    "name": name,
                    "kind": msg.payload.get("kind") or "",
                    "args": _parse_tool_args(msg.payload.get("arguments")),
                })
                continue

            if msg.type == TunnelMessageType.CHAT_RESPONSE_TOOL_DELTA:
                # 流式工具帧：id 与 name 分批到达，两者齐了才够渲染一张卡片。
                # 参数增量不单独转发 —— 委派侧的工具卡片只在 start 时取一次
                # 参数，中途的半截 JSON 没有展示价值。
                idx = int(msg.payload.get("index", 0))
                state = tool_delta_state.setdefault(idx, {"call_id": "", "name": "", "args_buf": ""})
                if msg.payload.get("id"):
                    state["call_id"] = str(msg.payload["id"])
                if msg.payload.get("name"):
                    state["name"] = str(msg.payload["name"])
                if msg.payload.get("arguments_delta"):
                    state["args_buf"] += str(msg.payload["arguments_delta"])
                call_id = state["call_id"]
                if not call_id or not state["name"] or call_id in tool_names:
                    continue
                tool_names[call_id] = state["name"]
                await _emit(on_event, STREAM_TOOL, {
                    "toolCallId": call_id,
                    "phase": "start",
                    "name": state["name"],
                    "kind": msg.payload.get("kind") or "",
                    "args": _parse_tool_args(state["args_buf"]),
                })
                continue

            if msg.type == TunnelMessageType.CHAT_RESPONSE_TOOL_RESULT:
                call_id = str(msg.payload.get("call_id") or "")
                if not call_id:
                    continue
                ok = bool(msg.payload.get("ok", True))
                await _emit(on_event, STREAM_TOOL, {
                    "toolCallId": call_id,
                    "phase": "result",
                    "name": tool_names.get(call_id, ""),
                    "result": msg.payload.get("result"),
                    "isError": not ok,
                    "error": msg.payload.get("error") if not ok else None,
                    "latency_ms": int(msg.payload.get("latency_ms") or 0),
                })
                continue

            content = msg.payload.get("content", "")
            if content:
                visible = stream_sanitizer.feed(content)
                if not visible:
                    continue
                accepted = _accumulate(visible)
                if accepted:
                    await _emit(on_event, STREAM_TEXT, {"delta": accepted})
    except asyncio.TimeoutError:
        # 走到这里说明 AsyncChatStream 内部的 idle_timeout（CHAT_STREAM_IDLE_TIMEOUT_S）
        # 直接以 TimeoutError 上抛（heartbeat 未开时才会发生）。委派开了 heartbeat，
        # 正常路径是 async for 自然结束、received_done 保持 False。
        terminal = DelegationStatus.timeout
        error = f"智能体连续 {idle_timeout_s:.0f} 秒无响应"
    except ConnectionError as exc:
        terminal = DelegationStatus.error
        error = str(exc)
    except asyncio.CancelledError:
        # 调用方所在的任务被取消（比如父 SSE 断连）：先停上游再把取消传下去
        await _cancel_upstream()
        raise
    except Exception as exc:  # noqa: BLE001 — 委派失败不允许把编排器打断
        logger.warning(
            "delegation: unexpected failure instance=%s: %s", instance_id, exc,
            exc_info=True,
        )
        terminal = DelegationStatus.error
        error = str(exc)

    # 流自然结束但没收到 CHAT_RESPONSE_DONE —— 说明 AsyncChatStream 的 idle
    # timeout 触发了（连续 idle_timeout_s 秒无真实数据），Agent 已无响应。
    if terminal is None and not received_done:
        terminal = DelegationStatus.timeout
        error = f"智能体连续 {idle_timeout_s:.0f} 秒无响应"

    # 清洗器尾巴：流结束时缓冲里可能还压着半个疑似 ``<think`` 开标签，
    # 不 flush 出来这段正文就会被静默吞掉。
    tail = stream_sanitizer.flush()
    if tail:
        accepted = _accumulate(tail)
        if accepted:
            await _emit(on_event, STREAM_TEXT, {"delta": accepted})

    if terminal in (DelegationStatus.timeout, DelegationStatus.cancelled):
        await _cancel_upstream()

    text = "".join(text_parts)
    if terminal is None:
        terminal = DelegationStatus.ok if text.strip() else DelegationStatus.empty

    result = DelegationResult(
        status=terminal,
        instance_id=instance_id,
        text=text,
        error=error,
        latency_ms=_elapsed_ms(),
        usage=usage,
        truncated=truncated,
    )
    logger.info(
        "delegation: instance=%s status=%s latency=%dms chars=%d tokens=%s",
        instance_id, result.status.value, result.latency_ms, len(text),
        usage.get("output_tokens", 0),
    )
    return result
