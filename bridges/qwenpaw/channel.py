"""QwenPaw channel that connects to the StaffOS workspace tunnel.

Inbound: tunnel ``chat.request`` frames are converted into queue payloads and
consumed through QwenPaw's regular channel pipeline (``AgentRequest`` -> agent
loop), so the agent keeps its native session, memory and skill capabilities.

Outbound: completed message events are forwarded back through the tunnel as
``chat.response.chunk`` / ``chat.response.thinking`` frames; ``.done`` is sent
once the whole request finished, ``.error`` on failures.
"""

from __future__ import annotations

import ast
import asyncio
import json
import logging
import re
import time
from typing import Any, Iterator

logger = logging.getLogger("qwenpaw_staffos_bridge.channel")

try:
    from qwenpaw.app.channels.base import BaseChannel
except ImportError:  # pragma: no cover - exercised only outside QwenPaw
    BaseChannel = object  # type: ignore[assignment,misc]

_BASE_CHANNEL_KWARGS = (
    "show_tool_details",
    "filter_tool_messages",
    "filter_thinking",
    "no_text_debounce",
)

# Tool call / output message types are forwarded as dedicated tunnel frames
# (chat.response.tool / .tool.result) so the workbench renders tool cards.
# Letting BaseChannel render them as markdown text chunks breaks the frontend:
# consecutive chunks are concatenated without separators, so the ``` fences
# collide and the whole reply renders scrambled.
_TOOL_CALL_TYPES = frozenset({"plugin_call", "function_call", "mcp_tool_call"})
_TOOL_OUTPUT_TYPES = frozenset({
    "plugin_call_output",
    "function_call_output",
    "mcp_tool_call_output",
})

# 引擎消息类型 -> 平台的工具来源标签。MCP 工具走独立的消息类型，认得出来；
# plugin_call 在 QwenPaw 里既是内建工具也是插件工具，留空让平台按工具名细分
# （Shell 命令、技能这些只能从名字看出来）。
_TOOL_KIND_BY_TYPE = {
    "mcp_tool_call": "mcp",
    "function_call": "",
    "plugin_call": "",
}

_TOOL_RESULT_MAX_CHARS = 8000

# 知识库检索工具：其 search 命中在工作台对话结尾展示为"引用来源"文件列表
# （参照 Dify 引用文件展示）。工具结果发往工作台前会被扁平化并截断到 8000 字符，
# 无法可靠解析，故在截断前从完整输出抽取精简命中，随结果帧 payload.kb_hits 透传。
_KB_TOOL_NAME = "staffos_knowledge"

# 引用点击展开时展示的召回文本块正文上限。完整 content 可能数 KB，逐命中截断
# 以控制隧道帧与持久化事件的体积。
_CITE_CONTENT_MAX_CHARS = 2000

# 审批卡片里展示的工具参数上限（写文件类工具的 content 可能极大）。
_APPROVAL_PARAMS_MAX_CHARS = 2000

# approval_request_id -> chat 请求上下文 的记录上限，防止孤儿条目无限累积。
_APPROVAL_TRACKING_MAX = 256
# 超时守护的额外余量：引擎自己 resolve(TIMEOUT) 也需要一点时间，等过这个余量
# 再补结论帧，免得和引擎的正常结论抢在同一刻。
_APPROVAL_EXPIRY_GRACE_S = 2.0


def _truncate_result(text: str) -> str:
    if len(text) <= _TOOL_RESULT_MAX_CHARS:
        return text
    return text[:_TOOL_RESULT_MAX_CHARS] + "\n…(truncated)"


# QwenPaw 运行时会把工具返回的 ToolResponse（pydantic 模型）str() 化后作为
# output 文本，形如 ``content=[TextBlock(type='text', text='{...}')]``——不是
# JSON，json.loads 必然失败（生产实测：kb_hits 因此从未抽出、引用不显示）。
# 从这种 model-str 里按 Python 字符串字面量抽回 text 字段。
_MODEL_STR_TEXT_RE = re.compile(r"\btext=('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")")


def _texts_from_model_str(s: str) -> list[str]:
    parts: list[str] = []
    for m in _MODEL_STR_TEXT_RE.finditer(s):
        try:
            parts.append(str(ast.literal_eval(m.group(1))))
        except (ValueError, SyntaxError):
            continue
    return parts


def _flatten_tool_output(output: Any) -> str:
    """Flatten a tool output into plain text (no truncation).

    QwenPaw serializes outputs either as a plain string, a JSON array of
    content blocks ({type: text/thinking, ...}), or a str()-ed pydantic
    ToolResponse (``content=[TextBlock(...)]``); extract the text pieces.
    """
    if output is None:
        return ""
    if isinstance(output, str):
        try:
            output = json.loads(output)
        except (json.JSONDecodeError, ValueError):
            if "Block(" in output:
                parts = _texts_from_model_str(output)
                if parts:
                    return "\n".join(parts)
            return output
    if isinstance(output, list):
        parts: list[str] = []
        for block in output:
            if not isinstance(block, dict):
                continue
            text = block.get("text") or block.get("thinking") or ""
            if text:
                parts.append(str(text))
        return "\n".join(parts)
    if isinstance(output, dict):
        return json.dumps(output, ensure_ascii=False)
    return str(output)


def _tool_output_text(output: Any) -> str:
    """Flatten a tool output into plain text for the workbench tool card."""
    return _truncate_result(_flatten_tool_output(output))


def _kb_hits_from_output(output: Any) -> list[dict[str, Any]] | None:
    """从知识库检索工具的完整输出里抽取精简命中，供后端聚合成引用来源。

    工具返回 ``_json_result`` 后为 ApiResponse ``{code, ..., data: KnowledgeSearchResult}``。
    保留后端去重展示所需字段，正文 content 截断到 _CITE_CONTENT_MAX_CHARS（供引用
    点击展开时展示召回文本块），kb_id 随每条命中透传（供前端跳转知识库页面）。
    结构不符或非 search 结果（无 hits）时返回 None。
    """
    text = _flatten_tool_output(output)
    if not text:
        return None
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    src = data if isinstance(data, dict) else payload
    hits = src.get("hits")
    if not isinstance(hits, list):
        return None
    kb_id = str(src.get("kb_id") or "").strip()
    compact: list[dict[str, Any]] = []
    for h in hits:
        if not isinstance(h, dict):
            continue
        meta = h.get("metadata") if isinstance(h.get("metadata"), dict) else None
        content = h.get("content")
        compact.append({
            "document_id": h.get("document_id"),
            "document_title": h.get("document_title"),
            "snippet": h.get("snippet"),
            "chunk_ordinal": h.get("chunk_ordinal"),
            **({"kb_id": kb_id} if kb_id else {}),
            **({"content": content[:_CITE_CONTENT_MAX_CHARS]}
               if isinstance(content, str) and content else {}),
            **({"metadata": {"document_name": meta.get("document_name")}}
               if meta and meta.get("document_name") else {}),
        })
    return compact or None


def _session_id_for(workspace_id: str, request_id: str, session_key: str = "") -> str:
    """会话级 session key，前缀仍是 ``workspace:<workspace_id>``。

    QwenPaw 按 ``(channel, session_id, priority)`` 分队列，每个队列**一个消费者
    协程严格串行**（``ChannelManager._consume_queue``）。工作台一个用户只有一个
    workspace，若所有对话共用 ``workspace:<id>``，任何一条 run 卡住（等审批、
    长工具调用）都会把该用户全部新对话堵死，且没有任何反馈。
    因此带上平台侧会话 id，让不同对话落到各自的队列并发执行。

    前缀保持不变，``qwenpaw_session.clear_workspace_session`` 据此按前缀清理整个
    workspace 的会话。平台未透传 session_key 时（群聊、定时任务等路径）沿用旧的
    workspace 级 key。
    """
    if not workspace_id:
        return f"staffos:{request_id}"
    if session_key:
        return f"workspace:{workspace_id}:{session_key}"
    return f"workspace:{workspace_id}"


def _extract_full_content(messages: list[dict[str, Any]]) -> str:
    """Concatenate message contents so system prompt and context reach the agent."""
    parts: list[str] = []
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, list):
            texts = []
            for item in content:
                if isinstance(item, str):
                    texts.append(item)
                elif isinstance(item, dict) and item.get("text"):
                    texts.append(str(item["text"]))
            content = "\n".join(texts)
        if content:
            parts.append(str(content))
    return "\n\n".join(parts)


def build_chat_payload(
    request_id: str,
    trace_id: str,
    messages: list[dict[str, Any]],
    workspace_id: str,
    no_reply: bool,
    session_key: str = "",
    approval_level: str = "",
) -> dict[str, Any]:
    """Queue payload for one tunnel chat request.

    The ``meta`` dict becomes ``send_meta`` inside BaseChannel's consume loop,
    which is how request/trace ids reach ``send()`` and the completion hooks.

    ``approval_level`` 是本轮的工具审批档位，最终落到 AgentRequest 的
    ``request_context.approval_level``（见 build_agent_request_from_native）。
    """
    payload = {
        "request_id": request_id,
        "trace_id": trace_id,
        "messages": messages,
        "workspace_id": workspace_id,
        "no_reply": no_reply,
        "session_id": _session_id_for(workspace_id, request_id, session_key),
        "meta": {
            "request_id": request_id,
            "trace_id": trace_id,
            "no_reply": no_reply,
        },
    }
    if approval_level:
        payload["approval_level"] = approval_level
    return payload


class StaffOSChannel(BaseChannel):  # type: ignore[misc]
    """QwenPaw channel backed by the StaffOS tunnel WebSocket."""

    channel = "staffos"
    uses_manager_queue = True

    # 只让 reasoning 走 BaseChannel 的流式钩子：思考文本按 token 增量下发。
    # message / 工具消息仍走 on_event_message_completed，保持 send() 的段落
    # 分隔与 tool / tool.result 帧逻辑不变。
    _STREAMABLE_TYPES = frozenset({"reasoning"})

    def __init__(
        self,
        process: Any,
        on_reply_sent: Any = None,
        *,
        api_url: str = "",
        tunnel_url: str = "",
        instance_id: str = "",
        token: str = "",
        **base_kwargs: Any,
    ) -> None:
        super().__init__(process=process, on_reply_sent=on_reply_sent, **base_kwargs)
        self._bridge_api_url = api_url
        self._bridge_tunnel_url = tunnel_url
        self._bridge_instance_id = instance_id
        self._bridge_token = token
        self._client: Any = None
        self._no_reply_ids: set[str] = set()
        # call_id -> monotonic start, for tool.result latency_ms.
        self._tool_started_at: dict[str, float] = {}
        # Requests that already received a text chunk; later text segments
        # get a blank-line separator so markdown paragraphs stay intact.
        self._chunked_request_ids: set[str] = set()
        # approval_request_id -> (chat request_id, trace_id)，用于把审批结论帧
        # 回发到发起该审批的那条 run 的流里。
        self._approval_reply: dict[str, tuple[str, str]] = {}
        # approval_request_id -> 超时守护任务，见 _watch_approval_timeout。
        self._approval_watchdogs: dict[str, asyncio.Task] = {}
        # BaseChannel 默认 streaming_enabled=False，此时 reasoning 只在整段思考
        # 结束时经 on_event_message_completed 给一次，工作台看到的就是"一次性
        # 输出"。打开后 reasoning 走 on_streaming_start/delta/end 实时下发。
        self.streaming_enabled = True
        # request_id -> 当前 reasoning 段已下发的文本，用于把累计文本转成增量。
        self._thinking_sent: dict[str, str] = {}

    @classmethod
    def from_config(
        cls,
        process: Any,
        config: Any,
        on_reply_sent: Any = None,
        **kwargs: Any,
    ) -> "StaffOSChannel":
        base_kwargs = {k: v for k, v in kwargs.items() if k in _BASE_CHANNEL_KWARGS}
        return cls(
            process=process,
            on_reply_sent=on_reply_sent,
            api_url=str(getattr(config, "api_url", "") or ""),
            tunnel_url=str(getattr(config, "tunnel_url", "") or ""),
            instance_id=str(getattr(config, "instance_id", "") or ""),
            token=str(getattr(config, "token", "") or ""),
            **base_kwargs,
        )

    # ── lifecycle ────────────────────────────────────────────────────

    async def start(self) -> None:
        from .tunnel_client import TunnelCallbacks, TunnelClient

        if self._client is not None:
            logger.warning("StaffOS channel: closing previous tunnel client before restart")
            await self._client.close()

        callbacks = TunnelCallbacks(
            on_auth_ok=lambda: logger.info("StaffOS channel: tunnel authenticated"),
            on_auth_error=lambda reason: logger.error(
                "StaffOS channel: tunnel auth failed: %s", reason,
            ),
            on_close=lambda: logger.warning("StaffOS channel: tunnel connection closed"),
            on_reconnecting=lambda attempt: logger.info(
                "StaffOS channel: tunnel reconnecting (attempt #%d)", attempt,
            ),
        )
        self._client = TunnelClient(
            url=self._bridge_tunnel_url,
            # per-agent 的 api_url 必须往下传：共享宿主由 compose 托管时容器里没有
            # STAFFOS_API_URL，隧道地址只能从这里推
            api_url=self._bridge_api_url,
            instance_id=self._bridge_instance_id,
            token=self._bridge_token,
            on_chat_request=self._handle_chat_request,
            on_learning_task=self._handle_learning_task,
            on_approval_decision=self.handle_approval_decision,
            callbacks=callbacks,
        )
        logger.info("StaffOS channel: starting tunnel client")
        # Long-running: ChannelManager starts channels as background tasks.
        await self._client.run_forever()

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None

    # ── inbound: tunnel -> agent ─────────────────────────────────────

    async def _handle_chat_request(
        self,
        request_id: str,
        trace_id: str,
        messages: list[dict[str, Any]],
        workspace_id: str,
        no_reply: bool,
        session_key: str = "",
        approval_level: str = "",
    ) -> None:
        if self._enqueue is None:
            logger.error("StaffOS channel: enqueue unavailable, dropping request %s", request_id)
            await self._client.send_response_error(
                request_id, trace_id, "StaffOS channel is not ready yet",
            )
            return

        payload = build_chat_payload(
            request_id, trace_id, messages, workspace_id, no_reply, session_key,
            approval_level,
        )
        if no_reply:
            self._no_reply_ids.add(request_id)
        self._enqueue(payload)
        if no_reply:
            # Context injection: agent still consumes the message, but the
            # platform is released immediately and any reply is discarded.
            await self._client.send_response_done(request_id, trace_id)

    async def _handle_learning_task(self, task: dict[str, Any]) -> None:
        from .learning import process_learning_task

        await process_learning_task(task, instance_id=self._bridge_instance_id)

    async def handle_approval_decision(self, payload: dict[str, Any]) -> None:
        """平台下发的审批结论：直接 resolve QwenPaw 的 Future 解除 agent 阻塞。

        不走 ``/approval approve`` 命令消息：控制命令要靠 ``payload["content_parts"]``
        才能被 BaseChannel 识别，而 tunnel 的 chat payload 没有该字段，命令会退化
        成普通消息，与被阻塞的那条请求同属一个优先级队列并严格串行——必然死锁到
        审批超时。
        """
        request_id = str(payload.get("request_id") or "")
        if not request_id:
            logger.warning("StaffOS channel: approval decision without request_id")
            return
        try:
            from qwenpaw.app.approvals import get_approval_service
            from qwenpaw.security.tool_guard.approval import ApprovalDecision, ApprovalScope
        except ImportError:
            logger.error("StaffOS channel: approval service unavailable in this runtime")
            return

        approved = str(payload.get("decision") or "").lower() == "approve"
        scope_raw = str(payload.get("scope") or "").lower()
        decision = ApprovalDecision.APPROVED if approved else ApprovalDecision.DENIED
        # scope 只对批准有意义：similar 记录泛化规则，exact（缺省）只记录原文。
        scope = None
        if approved:
            scope = ApprovalScope.SIMILAR if scope_raw == "similar" else ApprovalScope.EXACT

        resolved = await get_approval_service().resolve_request(request_id, decision, scope=scope)
        if resolved is None:
            # 记录已被 GC/超时/其他入口消费掉，告诉工作台把卡片置为失效。
            status = "expired"
        else:
            status = "approved" if approved else "denied"
        await self._send_approval_status(request_id, status, scope)

    async def _send_approval_status(self, request_id: str, status: str, scope: Any) -> None:
        self._cancel_approval_watchdog(request_id)
        binding = self._approval_reply.pop(request_id, None)
        if binding is None or self._client is None:
            return
        chat_request_id, trace_id = binding
        payload: dict[str, Any] = {"request_id": request_id, "status": status}
        if scope is not None:
            payload["scope"] = getattr(scope, "value", str(scope))
        await self._client.send_response_approval(chat_request_id, trace_id, payload)

    def _cancel_approval_watchdog(self, request_id: str) -> None:
        task = self._approval_watchdogs.pop(request_id, None)
        if task is not None and not task.done():
            task.cancel()

    async def _watch_approval_timeout(self, request_id: str, timeout_seconds: float) -> None:
        """引擎侧审批超时后补一帧结论，平台才知道这张卡片已经作废。

        ``wait_for_approval`` 超时时是在 ApprovalService 内部直接
        ``resolve_request(TIMEOUT)``，不经过 ``handle_approval_decision``，
        因此 ``_send_approval_status`` 不会被调到——平台永远收不到
        ``approval.resolved``，工作台只能靠本地倒计时猜卡片是不是过期了，
        DB 里也没有这条结论可供历史回放。
        """
        try:
            await asyncio.sleep(timeout_seconds + _APPROVAL_EXPIRY_GRACE_S)
        except asyncio.CancelledError:
            return
        self._approval_watchdogs.pop(request_id, None)
        # 平台侧决策会先 pop 掉 binding；还在说明这次审批确实是等到超时的。
        if request_id not in self._approval_reply:
            return
        logger.info(
            "StaffOS channel: approval %s expired without a decision, "
            "notifying platform", request_id[:8],
        )
        await self._send_approval_status(request_id, "expired", None)

    def merge_requests(self, requests: list[Any]) -> Any:
        """同一 session 排队的多条请求逐条跑，绝不合并、绝不丢弃。

        消费者取出队首后会 drain 掉同队列的全部积压交给 ``_process_batch``；
        batch 长度 >1 且 payload 不是 native（本 channel 的 dict 没有
        ``content_parts``）时会走到这里。BaseChannel 的默认实现是为 AgentRequest
        写的：对 dict 取不到 ``input``，直接 ``return requests[0]``，其余请求被静默
        丢弃——既不执行也不回 ``done``/``error``，平台侧只能挂到 600s 流超时。

        每条 tunnel 请求都有独立的 request_id 且必须各自回帧，合并在协议上不成立。
        这里只放行队首，其余原样退回队列，由同一个消费者在下一轮继续处理。
        """
        if not requests:
            return None
        first, rest = requests[0], requests[1:]
        if not rest:
            return first
        if self._enqueue is None:
            logger.error(
                "StaffOS channel: enqueue unavailable, %d batched request(s) would be "
                "dropped; falling back to default merge", len(rest),
            )
            return super().merge_requests(requests)
        for payload in rest:
            self._enqueue(payload)
        logger.info("StaffOS channel: requeued %d batched request(s)", len(rest))
        return first

    def build_agent_request_from_native(self, native_payload: Any) -> Any:
        from qwenpaw.schemas import ContentType, TextContent

        text = _extract_full_content(native_payload.get("messages") or [])
        content_parts = [TextContent(type=ContentType.TEXT, text=text)] if text else []
        request = self.build_agent_request_from_user_content(
            channel_id=self.channel,
            sender_id=native_payload.get("workspace_id") or "workspace",
            session_id=native_payload["session_id"],
            content_parts=content_parts,
        )
        # Both consume paths read channel_meta as send_meta fallback.
        request.channel_meta = dict(native_payload.get("meta") or {})
        # 会话级工具审批档位。AgentRequest 是 extra="allow"，这个字段会被
        # AgentBuilder._build_request_context 原样并进 request_context，进而被
        # GuardedFunctionTool / PolicyGuardedTool / Driver 三条工具链读到，
        # 优先级高于 agent.json 里的 approval_level。不带则维持 agent 默认。
        approval_level = str(native_payload.get("approval_level") or "")
        if approval_level:
            request.request_context = {"approval_level": approval_level}
        return request

    # ── outbound: agent -> tunnel ────────────────────────────────────

    async def on_event_message_completed(
        self,
        request: Any,
        to_handle: str,
        event: Any,
        send_meta: dict[str, Any],
    ) -> None:
        stream_type = self._resolve_stream_type(event)
        if stream_type == "reasoning":
            await self._send_thinking(self._extract_text_from_event(event), send_meta)
            return
        if stream_type in _TOOL_CALL_TYPES:
            await self._send_tool_calls(event, send_meta)
            return
        if stream_type in _TOOL_OUTPUT_TYPES:
            await self._send_tool_results(event, send_meta)
            return
        await super().on_event_message_completed(request, to_handle, event, send_meta)

    async def send_approval_notification(
        self,
        *,
        session_id: str,
        user_id: str,
        request_id: str,
        tool_name: str,
        severity: str,
        result_summary: str,
        channel_meta: dict[str, Any] | None = None,
    ) -> None:
        """工具审批请求：发结构化帧，由工作台渲染成可操作的审批卡片。

        BaseChannel 的默认实现把审批正文当普通回复文本发出（`🛡️ Approval Required`
        加一串 `/approval approve` 提示），工作台只能看到一段 markdown 却无从操作，
        而 agent 循环此刻正阻塞等待批准，因此这里完全接管，不回落到文本 chunk。
        """
        del session_id, user_id
        meta = channel_meta or {}
        chat_request_id = str(meta.get("request_id") or "")
        trace_id = str(meta.get("trace_id") or "")
        if not chat_request_id or self._client is None:
            logger.warning(
                "StaffOS channel: approval %s has no chat request context, "
                "workbench cannot render it",
                request_id[:8],
            )
            return
        if chat_request_id in self._no_reply_ids:
            return

        payload: dict[str, Any] = {
            "request_id": request_id,
            "tool_name": tool_name,
            "severity": severity,
            "summary": result_summary,
        }
        detail = await self._approval_detail(request_id)
        payload.update(detail)

        # 有界：被其他入口消费时不会有结论帧回来清理对应条目。
        if len(self._approval_reply) > _APPROVAL_TRACKING_MAX:
            self._approval_reply.clear()
            for task in self._approval_watchdogs.values():
                task.cancel()
            self._approval_watchdogs.clear()
        self._approval_reply[request_id] = (chat_request_id, trace_id)
        timeout_seconds = detail.get("timeout_seconds")
        if isinstance(timeout_seconds, (int, float)) and timeout_seconds > 0:
            self._approval_watchdogs[request_id] = asyncio.create_task(
                self._watch_approval_timeout(request_id, float(timeout_seconds)),
            )
        await self._client.send_response_approval(chat_request_id, trace_id, payload)

    @staticmethod
    async def _approval_detail(request_id: str) -> dict[str, Any]:
        """补上 PendingApproval 里的结构化字段（参数、倒计时、审批目标）。

        create_pending 先入表再通知渠道，所以此刻必然查得到；查不到（已被 GC）
        时返回空 dict，卡片仍能靠 summary 渲染。
        """
        try:
            from qwenpaw.app.approvals import get_approval_service
        except ImportError:
            return {}
        pending = await get_approval_service().get_request(request_id)
        if pending is None:
            return {}
        detail: dict[str, Any] = {
            "findings_count": pending.findings_count,
            "created_at_ms": int(pending.created_at * 1000),
            "timeout_seconds": float(pending.timeout_seconds),
        }
        extra = pending.extra or {}
        tool_call = extra.get("tool_call")
        if isinstance(tool_call, dict) and isinstance(tool_call.get("input"), dict):
            params_text = json.dumps(tool_call["input"], ensure_ascii=False, indent=2)
            if len(params_text) > _APPROVAL_PARAMS_MAX_CHARS:
                params_text = params_text[:_APPROVAL_PARAMS_MAX_CHARS] + "\n…(truncated)"
            detail["params_text"] = params_text
        # governance 路径带上"仅本次 / 同类"两种审批目标，供卡片说明按钮差异。
        display = extra.get("display")
        if isinstance(display, dict):
            detail["exact_target"] = str(display.get("exact_target") or "")
            detail["similar_target"] = str(display.get("similar_target") or "")
        return detail

    async def on_event_content(
        self,
        request: Any,
        to_handle: str,
        event: Any,
        send_meta: dict[str, Any],
    ) -> bool:
        # Swallow in-flight tool output previews: BaseChannel would resend the
        # same truncated "⌛️ tool: ..." line on every delta, duplicating what
        # the tool.result frame reports once the call completes.
        del request, to_handle, send_meta
        return getattr(event, "type", None) == "data"

    async def send(
        self,
        to_handle: str,
        text: str,
        meta: dict[str, Any] | None = None,
    ) -> None:
        meta = meta or {}
        request_id = str(meta.get("request_id") or "")
        trace_id = str(meta.get("trace_id") or "")
        if not request_id or self._client is None:
            logger.debug("StaffOS channel: dropping send without request context")
            return
        if request_id in self._no_reply_ids:
            return
        if not text:
            return
        # The platform concatenates chunks verbatim; each completed message is
        # a full paragraph, so separate them to keep the markdown well-formed.
        if request_id in self._chunked_request_ids:
            text = "\n\n" + text
        else:
            self._chunked_request_ids.add(request_id)
        await self._client.send_response_chunk(request_id, trace_id, text)

    @staticmethod
    def _iter_data_contents(event: Any) -> Iterator[dict[str, Any]]:
        for item in getattr(event, "content", None) or []:
            # ContentType is a str Enum, so the "data" comparison holds for
            # both enum values and the plain strings used in tests.
            if getattr(item, "type", None) != "data":
                continue
            data = getattr(item, "data", None)
            if isinstance(data, dict):
                yield data

    async def _send_tool_calls(self, event: Any, meta: dict[str, Any] | None) -> None:
        meta = meta or {}
        request_id = str(meta.get("request_id") or "")
        trace_id = str(meta.get("trace_id") or "")
        if not request_id or self._client is None or request_id in self._no_reply_ids:
            return
        kind = _TOOL_KIND_BY_TYPE.get(self._resolve_stream_type(event), "")
        for data in self._iter_data_contents(event):
            call_id = str(data.get("call_id") or "")
            if not call_id:
                continue
            name = str(data.get("name") or "tool")
            arguments = data.get("arguments")
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments or {}, ensure_ascii=False)
            # Bounded: orphaned entries (call without result) would otherwise
            # accumulate over the channel's lifetime.
            if len(self._tool_started_at) > 512:
                self._tool_started_at.clear()
            self._tool_started_at[call_id] = time.monotonic()
            await self._client.send_response_tool(
                request_id, trace_id, call_id, name, arguments, kind=kind,
            )

    async def _send_tool_results(self, event: Any, meta: dict[str, Any] | None) -> None:
        meta = meta or {}
        request_id = str(meta.get("request_id") or "")
        trace_id = str(meta.get("trace_id") or "")
        if not request_id or self._client is None or request_id in self._no_reply_ids:
            return
        for data in self._iter_data_contents(event):
            call_id = str(data.get("call_id") or "")
            if not call_id:
                continue
            started = self._tool_started_at.pop(call_id, None)
            latency_ms = (
                int((time.monotonic() - started) * 1000) if started is not None else 0
            )
            output = data.get("output")
            kb_hits = (
                _kb_hits_from_output(output)
                if str(data.get("name") or "") == _KB_TOOL_NAME else None
            )
            await self._client.send_response_tool_result(
                request_id,
                trace_id,
                call_id=call_id,
                ok=True,
                result=_tool_output_text(output),
                latency_ms=latency_ms,
                kb_hits=kb_hits,
            )

    # ── outbound: reasoning 流式 ─────────────────────────────────────
    # BaseChannel 的流式钩子给的是"当前段累计文本"，而平台侧 thinking 帧是
    # 追加语义（前端 run.thinking_text += delta），所以这里只发未发过的尾巴。

    async def on_streaming_start(
        self,
        request: Any,
        to_handle: str,
        event: Any,
        send_meta: dict[str, Any],
        stream_type: str,
        accumulated_text: str = "",
    ) -> None:
        del request, to_handle, event, accumulated_text
        if stream_type != "reasoning":
            return
        request_id = str((send_meta or {}).get("request_id") or "")
        if request_id:
            self._thinking_sent[request_id] = ""

    async def on_streaming_delta(
        self,
        request: Any,
        to_handle: str,
        event: Any,
        send_meta: dict[str, Any],
        stream_type: str,
        accumulated_text: str = "",
    ) -> None:
        del request, to_handle, event
        if stream_type != "reasoning":
            return
        await self._send_thinking_delta(accumulated_text, send_meta)

    async def on_streaming_end(
        self,
        request: Any,
        to_handle: str,
        event: Any,
        send_meta: dict[str, Any],
        stream_type: str,
        accumulated_text: str = "",
    ) -> None:
        del request, to_handle, event
        if stream_type != "reasoning":
            return
        await self._send_thinking_delta(accumulated_text, send_meta)
        request_id = str((send_meta or {}).get("request_id") or "")
        self._thinking_sent.pop(request_id, None)

    async def _send_thinking_delta(
        self,
        accumulated: str,
        meta: dict[str, Any] | None,
    ) -> None:
        meta = meta or {}
        request_id = str(meta.get("request_id") or "")
        if not request_id:
            return
        sent = self._thinking_sent.get(request_id, "")
        # 累计文本与已发内容不同源（理论上不会发生）时整段重发：宁可重复，
        # 也不丢思考过程。
        if not accumulated.startswith(sent):
            sent = ""
        delta = accumulated[len(sent):]
        if not delta:
            return
        await self._send_thinking(delta, meta)
        # 发送成功后再记账：中途取消/失败时下一帧会把这段补上。
        self._thinking_sent[request_id] = accumulated

    async def _send_thinking(self, text: str, meta: dict[str, Any] | None) -> None:
        meta = meta or {}
        request_id = str(meta.get("request_id") or "")
        trace_id = str(meta.get("trace_id") or "")
        if not request_id or self._client is None or request_id in self._no_reply_ids:
            return
        if text:
            await self._client.send_response_thinking(request_id, trace_id, text)

    async def _on_process_completed(
        self,
        request: Any,
        to_handle: str,
        send_meta: dict[str, Any],
    ) -> None:
        request_id = str((send_meta or {}).get("request_id") or "")
        trace_id = str((send_meta or {}).get("trace_id") or "")
        if not request_id or self._client is None:
            return
        self._chunked_request_ids.discard(request_id)
        self._thinking_sent.pop(request_id, None)
        if request_id in self._no_reply_ids:
            # done was already sent when the request was enqueued
            self._no_reply_ids.discard(request_id)
            return
        await self._client.send_response_done(request_id, trace_id)

    async def _on_consume_error(
        self,
        request: Any,
        to_handle: str,
        err_text: str,
    ) -> None:
        meta = getattr(request, "channel_meta", None) or {}
        request_id = str(meta.get("request_id") or "")
        trace_id = str(meta.get("trace_id") or "")
        if not request_id or self._client is None:
            logger.error("StaffOS channel: consume error without request context: %s", err_text)
            return
        # 有请求上下文时也要落日志：这条文本原样进 run.error 事件，前端只显示
        # 「运行失败：xxx」。上游给的常常是 "Internal error" 这种无信息量的串，
        # Pod 日志里没有对应记录就无从往回追是哪一步、哪个模型出的问题。
        logger.error(
            "StaffOS channel: consume error (request=%s trace=%s): %s",
            request_id, trace_id, err_text,
        )
        self._chunked_request_ids.discard(request_id)
        self._thinking_sent.pop(request_id, None)
        if request_id in self._no_reply_ids:
            self._no_reply_ids.discard(request_id)
            return
        await self._client.send_response_error(request_id, trace_id, err_text)
