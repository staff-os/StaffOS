"""把一帧 ``chat.response.*`` 翻成 AgentEventEmitter 事件。

这段翻译过去在仓库里有四份互相漂移的副本（``api/external.py``、
``api/portal/workbench.py``、``services/delegation.py``、
``services/instance_schedule_service.py``）。新增第五份的代价太高，所以先把**逐帧
翻译**这一层收口在这里：它是四份里完全同构的部分。``api/external.py`` 已经改成走
这一份（2026-09-11，它此前压根没记 run，是照着 Dify 事件另写的一套映射）。

外层控制流有意留给调用方——预算门禁、超时时长、失败怎么记账、要不要往 SSE 里
``yield``，每个调用方都不一样，硬塞进来只会把参数表变成开关集合。调用方拿到
:class:`ChatFrameState` 自己决定收尾动作即可。

``workbench.py`` 那份暂时没动：它在同一个循环里夹着 ``yield`` 往 SSE 吐，改造要
连生成器结构一起动，风险与本次修复无关。见 docs/后台任务运行可见与自动汇报.md。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

logger = logging.getLogger(__name__)

FrameOutcome = Literal["continue", "done", "error"]


@dataclass
class BackgroundTaskInfo:
    """收尾帧带回来的一条「仍在后台跑」的任务。"""

    task_id: str
    description: str
    task_type: str = ""
    started_at: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "description": self.description,
            "task_type": self.task_type,
            "started_at": self.started_at,
        }


@dataclass
class ChatFrameState:
    """一轮流式消费过程中攒下来的东西。调用方在收尾时读它。"""

    full_response: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    #: 收尾帧里的 ``error`` 文案，只有 outcome == "error" 时有值。
    error: str | None = None
    #: 收尾帧里的后台任务快照。``None`` 表示这个引擎没上报（老 bridge），
    #: 与「上报了但是空的」不是一回事——后者才是「都跑完了」。
    background_tasks: list[BackgroundTaskInfo] | None = None
    tool_started_at: dict[str, float] = field(default_factory=dict)


def parse_background_tasks(payload: dict[str, Any]) -> list[BackgroundTaskInfo] | None:
    """读收尾帧里的 ``background_tasks``。字段缺失返回 ``None``。"""
    raw = payload.get("background_tasks")
    if not isinstance(raw, list):
        return None
    tasks: list[BackgroundTaskInfo] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        task_id = str(item.get("task_id") or "")
        if not task_id:
            continue
        started_at = item.get("started_at")
        tasks.append(BackgroundTaskInfo(
            task_id=task_id,
            description=str(item.get("description") or ""),
            task_type=str(item.get("task_type") or ""),
            started_at=int(started_at) if isinstance(started_at, (int, float)) else 0,
        ))
    return tasks


# ── 工具审批 ─────────────────────────────────────────────

# 交互型审批（AskUserQuestion）作答的规模上限。审批通道直通引擎，不设限就成了
# 一条往引擎塞任意大 payload 的旁路。一次提问最多问几个问题，8 条足够。
APPROVAL_ANSWERS_MAX_ITEMS = 8
APPROVAL_ANSWER_MAX_CHARS = 2000


def approval_expires_at(payload: dict[str, Any]) -> datetime | None:
    """审批倒计时终点：引擎侧的创建时刻 + 超时时长，缺字段则不显示倒计时。"""
    created_ms = payload.get("created_at_ms")
    timeout_s = payload.get("timeout_seconds")
    if not isinstance(created_ms, (int, float)) or not isinstance(timeout_s, (int, float)):
        return None
    return datetime.fromtimestamp(created_ms / 1000 + timeout_s, tz=timezone.utc)


def approval_answers(raw: Any) -> dict[str, str] | None:
    """引擎回帧里的作答，清洗成 问题 → 答案。不合规的条目丢掉而不是整帧失败。"""
    if not isinstance(raw, dict):
        return None
    answers = {
        str(question): answer
        for question, answer in raw.items()
        if isinstance(answer, str) and str(question).strip() and answer.strip()
    }
    return answers or None


async def apply_approval_frame(emitter, payload: dict[str, Any]) -> str | None:
    """把一帧 ``chat.response.approval`` 翻成 approval.required / approval.resolved。

    引擎此刻正阻塞等着有人拍板，这一轮不会结束。payload 里**没有** ``status`` 是新
    的待审批请求，有则是结论（含超时与失效）。

    返回 emitter 产出的平台 SSE 串：往 SSE 里吐的调用方直接 yield，不吐的丢掉即可
    ——事件本身已经落进 ``agent_run_events``。``request_id`` 缺失时返回 ``None``，
    没有它谁也回不了这条审批。
    """
    from app.schemas.agent_event import ApprovalStatus

    request_id = str(payload.get("request_id") or "")
    if not request_id:
        return None

    raw_status = str(payload.get("status") or "")
    if raw_status:
        try:
            status = ApprovalStatus(raw_status)
        except ValueError:
            # 认不出的结论按失效处理：宁可显示成「这条审批没了」，也不能让它
            # 在界面上永远挂着等人点。
            status = ApprovalStatus.EXPIRED
        return await emitter.approval_resolved(
            request_id=request_id, status=status,
            scope=payload.get("scope") or None,
            answers=approval_answers(payload.get("answers")),
        )

    params = payload.get("params")
    return await emitter.approval_required(
        request_id=request_id,
        tool_name=str(payload.get("tool_name") or "tool"),
        severity=str(payload.get("severity") or "MEDIUM"),
        summary=str(payload.get("summary") or ""),
        findings_count=int(payload.get("findings_count") or 0),
        params_text=payload.get("params_text") or None,
        params=params if isinstance(params, dict) else None,
        exact_target=payload.get("exact_target") or None,
        similar_target=payload.get("similar_target") or None,
        expires_at=approval_expires_at(payload),
    )


async def apply_chat_frame(emitter, chunk_msg, state: ChatFrameState) -> FrameOutcome:
    """消费一帧，返回本轮该继续、正常收尾还是失败收尾。

    返回 ``"done"`` / ``"error"`` 时**不**代调用方发 ``run_completed`` /
    ``run_error``：收尾还要带上调用方自己的口径（停止原因、失败记账），放在这里
    只会逼每个调用方再传一堆参数进来。用量与错误文案已经写进 *state*。
    """
    from app.schemas.agent_event import ToolSource
    from app.services.agent_event_emitter import usage_from_payload
    from app.services.tunnel.protocol import TunnelMessageType

    payload = chunk_msg.payload

    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_ERROR:
        # 用量跟着 error 帧一起记，口径与 done 相同：失败的轮次一样烧了 token。
        state.error = str(payload.get("error", "unknown"))
        state.input_tokens, state.output_tokens, state.cached_tokens = (
            usage_from_payload(payload)
        )
        state.background_tasks = parse_background_tasks(payload)
        return "error"

    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_DONE:
        state.input_tokens, state.output_tokens, state.cached_tokens = (
            usage_from_payload(payload)
        )
        state.background_tasks = parse_background_tasks(payload)
        return "done"

    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT:
        await _apply_agent_event(emitter, payload, state)
        return "continue"

    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_APPROVAL:
        # 吞掉这一帧的代价：审计里查不到这一轮被卡在哪个工具上，等 600 秒超时后
        # 只剩一句「跑完了」。定时任务、编排、外部 API 三条链路此前都是这样。
        await apply_approval_frame(emitter, payload)
        return "continue"

    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_TOOL:
        call_id = payload.get("call_id", "")
        if call_id:
            tool_args_raw = payload.get("arguments", "{}")
            try:
                tool_args = (
                    json.loads(tool_args_raw)
                    if isinstance(tool_args_raw, str)
                    else tool_args_raw
                )
            except (json.JSONDecodeError, TypeError):
                tool_args = {"raw": tool_args_raw}
            state.tool_started_at[call_id] = time.monotonic()
            await emitter.tool_invoked(
                call_id=call_id,
                name=payload.get("name", "unknown"),
                source=ToolSource.BUILTIN, args=tool_args,
            )
        return "continue"

    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_TOOL_RESULT:
        call_id = payload.get("call_id", "")
        if call_id:
            ok = bool(payload.get("ok", True))
            started = state.tool_started_at.pop(call_id, None)
            latency_ms = int(payload.get("latency_ms") or 0)
            if not latency_ms and started is not None:
                latency_ms = int((time.monotonic() - started) * 1000)
            await emitter.tool_completed(
                call_id=call_id, ok=ok, latency_ms=latency_ms,
                result=payload.get("result"),
                error=payload.get("error") if not ok else None,
            )
        return "continue"

    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_THINKING:
        thinking_text = payload.get("content", "")
        if thinking_text:
            await emitter.thinking_delta(thinking_text)
        return "continue"

    content = payload.get("content", "")
    if content:
        state.full_response += content
        await emitter.message_delta(content)
    return "continue"


async def _apply_agent_event(emitter, payload: dict[str, Any], state: ChatFrameState) -> None:
    """``chat.response.agent_event`` 直通帧：按 ``stream`` 分发。"""
    from app.schemas.agent_event import ToolSource

    ev_stream = payload.get("stream")
    ev_data = payload.get("data") or {}

    if ev_stream == "tool":
        call_id = str(ev_data.get("toolCallId") or "")
        if not call_id:
            return
        phase = ev_data.get("phase")
        if phase == "start":
            tool_name = str(ev_data.get("name") or "tool")
            args = ev_data.get("args")
            if not isinstance(args, dict):
                args = {} if args is None else {"raw": args}
            state.tool_started_at[call_id] = time.monotonic()
            await emitter.tool_invoked(
                call_id=call_id, name=tool_name,
                source=ToolSource.BUILTIN, args=args,
            )
        elif phase == "result":
            started = state.tool_started_at.pop(call_id, None)
            latency_ms = (
                int((time.monotonic() - started) * 1000)
                if started is not None else 0
            )
            is_error = ev_data.get("isError") is True
            await emitter.tool_completed(
                call_id=call_id, ok=not is_error,
                latency_ms=latency_ms, result=ev_data.get("result"),
                error=(
                    str(ev_data.get("error") or ev_data.get("result") or "")
                    if is_error else None
                ),
            )
        return

    if ev_stream == "progress":
        # 带 toolCallId 的挂工具卡片，不带的是轮次级，空消息表示清掉那行。
        prog_call_id = str(ev_data.get("toolCallId") or "")
        prog_message = str(ev_data.get("message") or "")
        if prog_call_id:
            if prog_message:
                await emitter.tool_progress(call_id=prog_call_id, message=prog_message)
        else:
            await emitter.run_progress(
                message=prog_message,
                phase=str(ev_data.get("phase") or "") or None,
            )
        return

    if ev_stream == "thinking":
        delta = ev_data.get("delta") or ev_data.get("text") or ""
        if delta:
            await emitter.thinking_delta(str(delta))
