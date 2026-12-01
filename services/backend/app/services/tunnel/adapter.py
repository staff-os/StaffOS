"""TunnelAdapter — unified WebSocket tunnel for backend <-> instance communication.

Replaces SSEListenerManager + AgentTransportAdapter + runtime HTTP adapters
with a single bidirectional WebSocket channel per instance.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from app.services.agent_output_sanitizer import (
    ThinkBlockStreamSanitizer,
    strip_think_blocks,
)
from app.services.runtime.messaging.envelope import MessageEnvelope
from app.services.runtime.transport.base import DeliveryResult
from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType
from app.services.workspace_delivery_registry import workspace_delivery_registry
from app.services.workspace_message_service import (
    get_collaboration_depth_limit,
)

logger = logging.getLogger(__name__)

NO_REPLY_BUFFER_SIZE = 30
# 通用助手转交给群外同事时，拉出来做名字匹配的组织花名册上限。取值只影响「能不能
# 认出这个名字」，不参与投递，所以宁可宽一点。
RECRUIT_ROSTER_LIMIT = 200
AUTH_TIMEOUT_S = 10
PING_INTERVAL_S = 30
PING_TIMEOUT_S = 45
# 隧道断开后，在途 chat 流的保留时长。实例重启/网络抖动通常几秒内就重连回来，
# 期间流的注册必须留着，否则重连后的帧全被 resolve_response 丢弃。超过这个宽限
# 仍没连回来才判定实例真的下线，给还挂着的流投递错误帧收尾——否则它们要空等到
# AsyncChatStream 的 idle timeout，run 会静默烂尾好几分钟。
STREAM_ORPHAN_GRACE_S = 90
# 记住多少个「已经没人接」的 request_id。只用来给日志和 cancel 去重，一轮
# 作废之后实例还会推几百帧上来（2026-09-09 那次是 378 帧），全放行的话日志刷屏、
# cancel 也会重复送。取值只影响去重窗口，超出就淘汰最老的。
ORPHAN_MEMO_MAX = 512
# chat 流的静默心跳间隔与放弃阈值。工具审批会让引擎阻塞数分钟且期间隧道上一帧
# 不发，而 portal 网关 /api/ 的 proxy_read_timeout 是 300s——不发心跳的话到浏览器
# 的 SSE 会先被掐断，run 被判为 aborted，待处理的审批也就再也点不动了。
CHAT_STREAM_HEARTBEAT_S = 25.0
CHAT_STREAM_IDLE_TIMEOUT_S = 600.0
# AsyncChatStream 的本地哨兵消息类型：只用于通知调用方「还活着」，不是协议帧，
# 不会出现在隧道上，调用方据此发一个下游保活信号即可。
STREAM_HEARTBEAT = "_stream.heartbeat"
MENTION_ALL_SENTINEL = "__all__"
_WS_CONTEXT_TTL = 5.0

# 工具审批档位，取值对齐 qwenpaw 的 ToolExecutionLevel。平台只放行这三档：
# smart（低风险自动放行）、off（从不询问）、strict（每个工具调用都要审批）。
# auto 不暴露给用户 —— 它只检查 guarded_tools 白名单，语义与 smart 高度重叠。
# 白名单与 send_chat_request 放在一起：谁往隧道上发这个字段，谁负责它的取值。
ALLOWED_APPROVAL_LEVELS = frozenset({"smart", "off", "strict"})


#: 思考强度的合法取值，与引擎的 ``VALID_EFFORT_LEVELS`` 对齐
#: （1.4.9 镜像 ``src/server/ws/handler.ts:127`` 里核过）。
#: 引擎收到不认的值会回 ``RUNTIME_CONFIG_INVALID`` 并且**整轮失败**，所以平台侧
#: 先挡一道：非法值当成没设，而不是把一轮对话搭进去。
EFFORT_LEVELS = ("low", "medium", "high", "max")


def sanitize_effort(value: str | None, *, where: str = "") -> str:
    """把思考强度收敛成引擎认识的取值，不认识的一律当成没设。

    口径与 :func:`sanitize_approval_level` 一致：宁可退回引擎默认，也不要因为一个
    拼错的档位让整轮对话失败。
    """
    if not value:
        return ""
    normalized = value.strip().lower()
    if normalized in EFFORT_LEVELS:
        return normalized
    logger.warning(
        "ignoring unknown effort=%r (%s)", value, where or "-",
    )
    return ""


def sanitize_approval_level(value: str | None, *, where: str = "") -> str:
    """把外部传进来的审批档位收敛成合法值。非法值丢弃而不是报错。

    丢弃后引擎回落到 agent 级默认（比 off 严格），失败方向是安全的；报错则会
    因为一个附带字段直接打断整段对话。
    """
    level = (value or "").strip().lower()
    if level and level not in ALLOWED_APPROVAL_LEVELS:
        logger.warning(
            "ignoring unknown approval_level=%r (%s)", value, where or "-",
        )
        return ""
    return level


# 委派时**永远不下发**的档位。见 narrow_for_delegation。
_NEVER_DELEGATED_LEVELS = frozenset({"off"})


def narrow_for_delegation(parent_level: str | None, *, where: str = "") -> str:
    """把父级会话的审批档位收敛成可以安全下发给子智能体的值。

    不变式：**委派只能收窄，永远不能放宽。**

    关键在于 ``approval_level`` 是 per-request 的，而且**outrank 子智能体自己
    agent.json 里的默认值**（见 :meth:`send_chat_request` 的文档）。于是父级会话
    选了什么，就会盖掉子智能体自己的设置：

    - ``strict`` / ``smart`` 下发 —— 它们既满足「不低于父级」，也不会把子智能体
      放松到比父级更松
    - ``off`` **不下发** —— 这是唯一一处真实的放宽。一个被配成 ``strict`` 的财务
      员工，会因为调用方这轮选了「从不询问」而在委派里变成不询问。省略之后引擎
      回落到该员工自己的默认（文档明写比 ``off`` 严格），既没放宽子智能体，也仍
      然满足「不低于父级 off」这个下限
    - 空串（父级本来就没选）原样透传，语义就是「各自用各自的默认」

    我们**读不到子智能体的 agent 级默认**（它在对方 Pod 的 agent.json 里，与
    P0-1「配置烘在 Pod 里」是同一条边界），所以做不了真正的 max()。这条规则是在
    只知道父级取值的前提下，可证明不会放宽的那一条。
    """
    level = sanitize_approval_level(parent_level, where=where)
    if level in _NEVER_DELEGATED_LEVELS:
        logger.info(
            "delegation: not propagating approval_level=%r, "
            "falling back to the sub-agent's own default (%s)",
            level, where or "-",
        )
        return ""
    return level


@dataclass
class _WorkspaceContext:
    workspace_name: str
    members: list[dict[str, str]]
    recent_messages: list
    # 团队负责人(TL)实例 id；用于给 TL 注入「可招募外部 AI 员工」的提示。
    coordinator_instance_id: str | None
    fetched_at: float


def _parse_delegation(response: str) -> tuple[str, str] | None:
    stripped = response.strip()
    for prefix in ("delegate:", "escalate:"):
        if stripped.lower().startswith(prefix):
            target = stripped[len(prefix):].strip().split()[0] if stripped[len(prefix):].strip() else ""
            if target:
                return (prefix.rstrip(":"), target)
    return None


def _format_attachment_refs(attachments: list[dict]) -> str:
    if not attachments:
        return ""
    lines = []
    for idx, att in enumerate(attachments, 1):
        name = att.get("name", "unnamed")
        size = att.get("size", 0)
        ct = att.get("content_type", "")
        fid = att.get("id", "")
        if size >= 1024 * 1024:
            size_str = f"{size / (1024 * 1024):.1f}MB"
        elif size >= 1024:
            size_str = f"{size / 1024:.0f}KB"
        else:
            size_str = f"{size}B"
        parts = [name, size_str]
        if ct:
            parts.append(ct)
        lines.append(f"[附件{idx}: {', '.join(parts)}, file_id: {fid}]")
    lines.append("(可使用 staffos_file_download 工具下载附件到工作台)")
    return "\n".join(lines)


def _format_user_content(sender_name: str, text: str, attachments: list[dict]) -> str:
    content = f"[{sender_name}]: {text}"
    ref = _format_attachment_refs(attachments)
    if ref:
        content += "\n" + ref
    return content


def _extract_mentions(
    text: str,
    members: list[dict],
    self_name: str,
    *,
    exclude_names: list[str] | None = None,
) -> list[dict]:
    """Parse @name from agent response, matching all workspace members (agent + human).

    Uses negative lookahead to avoid prefix false positives (e.g. @test matching @test-2).
    ``exclude_names`` suppresses mentions of the upstream sender so that
    gratuitous acknowledgements like "@咕咕嘎嘎 收到！" don't trigger a
    collaboration round-trip back to the original requester.
    """
    skip = {self_name}
    if exclude_names:
        skip.update(exclude_names)
    results = []
    for m in members:
        name = m.get("name", "")
        if not name or name in skip:
            continue
        if re.search(rf"@{re.escape(name)}(?![\w-])", text):
            results.append(m)
    return results


def _is_general_assistant(inst: Any) -> bool:
    """这条回复是不是通用助手发的。"""
    from app.services.builtin_agents import GENERAL_ASSISTANT_TEMPLATE_SLUG

    return bool(getattr(inst, "is_builtin", False)) and (
        getattr(inst, "template_slug", None) == GENERAL_ASSISTANT_TEMPLATE_SLUG
    )


async def _recruit_outside_mentions(
    workspace_id: str,
    text: str,
    *,
    self_name: str,
    exclude_names: list[str] | None,
) -> list[dict]:
    """通用助手 @ 了群外的同事：把人拉进群，返回可以照常投递的 mention 项。

    ``_extract_mentions`` 只在群成员里找名字，所以「把这件事转交给群外的某某」在那
    一步天然匹配不到 —— 转交就静悄悄断在这里：用户看到助手说「已交给 X」，然后
    没有下文，群里也不会多出一个人。

    只认组织花名册里的名字（``list_recruitable_agents``：同集群、尚未入群），匹配规
    则与群内 @ 完全一致，不去猜 ``@`` 后面那串到哪儿结束 —— 猜出来的名字要么招不到
    人，要么招错人。

    单独开一个 session：这一路要 ``add_agent``（内部自己 commit），不该把投递用的
    那个 session 中途提交掉。
    """
    from sqlalchemy import select

    from app.core.deps import async_session_factory
    from app.models.base import not_deleted
    from app.models.workspace import Workspace
    from app.services import workspace_service

    recruited: list[dict] = []
    async with async_session_factory() as db:
        roster = await workspace_service.list_recruitable_agents(
            db, workspace_id, limit=RECRUIT_ROSTER_LIMIT,
        )
        hits = _extract_mentions(text, roster, self_name, exclude_names=exclude_names)
        if not hits:
            return []

        # 拉人得记在某个人名下，用建群的人（群一定有 created_by）。
        owner_id = (await db.execute(
            select(Workspace.created_by).where(
                Workspace.id == workspace_id, not_deleted(Workspace),
            )
        )).scalar_one_or_none()
        if not owner_id:
            logger.warning(
                "workspace %s has no owner, skip recruiting %s",
                workspace_id, [h["name"] for h in hits],
            )
            return []

        for hit in hits:
            if not await workspace_service.invite_agent_idempotent(
                db, workspace_id, hit["id"], owner_id,
            ):
                # 没拉进来就别派活：人不在群里，投递过去也落不到这个群的上下文。
                continue
            logger.info(
                "General assistant recruited %s into workspace %s",
                hit["name"], workspace_id,
            )
            recruited.append({"type": "agent", "id": hit["id"], "name": hit["name"]})
    return recruited


class _InstanceConnection:
    """Tracks a single WebSocket tunnel connection to an instance."""

    __slots__ = (
        "ws", "instance_id", "connected_at", "last_pong",
        "msg_count_in", "msg_count_out",
        "_pending_responses", "_instance_streams",
    )

    def __init__(
        self, ws: WebSocket, instance_id: str,
        instance_streams: dict[str, asyncio.Queue[TunnelMessage]],
    ) -> None:
        self.ws = ws
        self.instance_id = instance_id
        self.connected_at = time.monotonic()
        self.last_pong = time.monotonic()
        self.msg_count_in = 0
        self.msg_count_out = 0
        self._pending_responses: dict[str, asyncio.Future[TunnelMessage]] = {}
        self._instance_streams = instance_streams

    def create_response_future(self, request_id: str) -> asyncio.Future[TunnelMessage]:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[TunnelMessage] = loop.create_future()
        self._pending_responses[request_id] = fut
        return fut

    def register_stream(self, request_id: str) -> asyncio.Queue[TunnelMessage]:
        q: asyncio.Queue[TunnelMessage] = asyncio.Queue()
        self._instance_streams[request_id] = q
        return q

    def unregister_stream(self, request_id: str) -> None:
        self._instance_streams.pop(request_id, None)

    def resolve_response(self, reply_to: str, msg: TunnelMessage) -> bool:
        queue = self._instance_streams.get(reply_to)
        if queue is not None:
            queue.put_nowait(msg)
            if msg.type in (
                TunnelMessageType.CHAT_RESPONSE_DONE,
                TunnelMessageType.CHAT_RESPONSE_ERROR,
            ):
                self._instance_streams.pop(reply_to, None)
            return True
        fut = self._pending_responses.pop(reply_to, None)
        if fut and not fut.done():
            fut.set_result(msg)
            return True
        return False

    def cancel_pending_responses(self) -> None:
        """Fail the one-shot request/response futures this connection owned.

        Deliberately does NOT touch ``_instance_streams``: that dict is the
        adapter-level, per-instance registry of in-flight chat streams, shared
        by reference across reconnects. A stream outlives the socket that
        started it — dropping the registration here would orphan the run's
        queue, and every frame the instance sends after reconnecting would be
        discarded by ``resolve_response`` until the idle timeout fires.
        """
        for fut in self._pending_responses.values():
            if not fut.done():
                fut.cancel()
        self._pending_responses.clear()


class TunnelAdapter:
    """Unified tunnel adapter — manages WS connections and implements TransportAdapter."""

    transport_id = "agent"

    def __init__(self) -> None:
        self._connections: dict[str, _InstanceConnection] = {}
        self._ping_tasks: dict[str, asyncio.Task] = {}
        self._stats = {"total_connections": 0, "total_messages_in": 0, "total_messages_out": 0}
        self._ws_context_cache: dict[str, _WorkspaceContext] = {}
        self._instance_streams: dict[str, dict[str, asyncio.Queue[TunnelMessage]]] = {}
        # 断线宽限任务，per-instance；重连时取消，到点未取消则给残留流收尾。
        self._orphan_tasks: dict[str, asyncio.Task] = {}
        # 已判定为孤儿的 request_id（见 _handle_orphan_response）。
        self._orphan_requests: OrderedDict[str, None] = OrderedDict()
        # 因空闲超时被**我们自己**放弃的 request_id。这些轮次的后续帧同样是孤儿，
        # 但不该反手 cancel：引擎大概率正忙着一次长工具调用。见 _handle_orphan_response。
        self._idle_giveups: OrderedDict[str, None] = OrderedDict()
        # 在跑的自发轮次消费任务。只为持一个强引用——create_task 的返回值不留着，
        # GC 可能在协程跑完之前就把任务回收了。
        self._pushed_run_tasks: set[asyncio.Task] = set()
        # Per-instance asyncio.Event that flips to "set" the moment the
        # WebSocket auth completes. Re-used (clear+set) across reconnects.
        # Stored permanently so concurrent waiters created before connect
        # share a single event instance.
        self._connected_events: dict[str, asyncio.Event] = {}

    @property
    def connected_instances(self) -> set[str]:
        return set(self._connections.keys())

    def _ensure_connected_event(self, instance_id: str) -> asyncio.Event:
        evt = self._connected_events.get(instance_id)
        if evt is None:
            evt = asyncio.Event()
            self._connected_events[instance_id] = evt
        if instance_id in self._connections and not evt.is_set():
            evt.set()
        return evt

    async def wait_until_connected(
        self, instance_id: str, *, timeout: float = 12.0,
    ) -> bool:
        """Block until `instance_id`'s tunnel is authenticated, or timeout.

        Returns True if connected within `timeout`, False otherwise. Used by
        the workbench chat endpoint to gracefully bridge the gap between
        AI-employee creation and the in-container tunnel client coming online.
        """
        if instance_id in self._connections:
            return True
        evt = self._ensure_connected_event(instance_id)
        try:
            await asyncio.wait_for(evt.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return False
        return instance_id in self._connections

    def get_connection(self, instance_id: str) -> WebSocket | None:
        conn = self._connections.get(instance_id)
        return conn.ws if conn else None

    # ── WebSocket lifecycle ──────────────────────────────────

    async def handle_websocket(self, ws: WebSocket) -> None:
        client_info = "-"
        try:
            client = ws.client
            if client:
                client_info = f"{client.host}:{client.port}"
        except Exception:
            pass
        logger.info("Tunnel: incoming WebSocket connection from %s", client_info)

        await ws.accept()

        try:
            raw = await asyncio.wait_for(ws.receive_json(), timeout=AUTH_TIMEOUT_S)
        except (asyncio.TimeoutError, WebSocketDisconnect, Exception) as e:
            logger.warning("Tunnel auth timeout or error from %s: %s", client_info, e)
            try:
                await ws.close(code=4001, reason="auth_timeout")
            except Exception:
                logger.warning("Tunnel: failed to close ws after auth timeout", exc_info=True)
            return

        auth_msg = TunnelMessage.from_dict(raw)
        if auth_msg.type != TunnelMessageType.AUTH:
            await self._send(ws, TunnelMessage(
                type=TunnelMessageType.AUTH_ERROR,
                payload={"reason": "expected_auth_message"},
            ))
            await ws.close(code=4002, reason="expected_auth")
            return

        instance_id = auth_msg.payload.get("instance_id", "")
        token = auth_msg.payload.get("token", "")

        if not instance_id or not token:
            await self._send(ws, TunnelMessage(
                type=TunnelMessageType.AUTH_ERROR,
                payload={"reason": "missing_credentials"},
            ))
            await ws.close(code=4003, reason="missing_credentials")
            return

        if not await self._verify_token(instance_id, token):
            await self._send(ws, TunnelMessage(
                type=TunnelMessageType.AUTH_ERROR,
                payload={"reason": "invalid_token"},
            ))
            await ws.close(code=4004, reason="invalid_token")
            return

        old_conn = self._connections.get(instance_id)
        if old_conn:
            logger.info("Tunnel: kicking previous connection for %s", instance_id)
            old_conn.cancel_pending_responses()
            try:
                await old_conn.ws.close(code=4010, reason="replaced")
            except Exception:
                logger.warning("Tunnel: failed to close old ws for %s", instance_id, exc_info=True)
            self._cleanup_instance(instance_id)

        # In-flight streams live in this adapter-level dict, not on the socket,
        # so they survive both reconnect paths (kick-and-replace above, and
        # disconnect-then-reconnect via _cleanup_instance).
        streams = self._instance_streams.setdefault(instance_id, {})
        conn = _InstanceConnection(ws, instance_id, streams)
        if streams:
            logger.info(
                "Tunnel: %d in-flight stream(s) survive reconnect for %s",
                len(streams), instance_id,
            )
        # Back in time — call off the "instance is gone" timer armed on disconnect.
        self._cancel_orphan_stream_timer(instance_id)
        self._connections[instance_id] = conn
        self._stats["total_connections"] += 1

        await self._send(ws, TunnelMessage(type=TunnelMessageType.AUTH_OK))
        logger.info("Tunnel: instance %s connected", instance_id)

        # Wake up any waiters parked in `wait_until_connected` for this
        # instance (e.g. workbench chat requests arriving before the tunnel
        # is online).
        self._ensure_connected_event(instance_id).set()

        self._broadcast_connection_event(instance_id, connected=True)

        ping_task = asyncio.create_task(self._ping_loop(instance_id))
        self._ping_tasks[instance_id] = ping_task

        replay_task = asyncio.create_task(self._safe_replay(instance_id))

        try:
            await self._message_loop(conn)
        except WebSocketDisconnect:
            logger.info("Tunnel: instance %s disconnected", instance_id)
        except Exception as e:
            logger.error("Tunnel: message loop error for %s: %s", instance_id, e)
        finally:
            replay_task.cancel()
            if self._connections.get(instance_id) is conn:
                self._cleanup_instance(instance_id)
                self._broadcast_connection_event(instance_id, connected=False)
            else:
                logger.info("Tunnel: instance %s handler exited (superseded by newer connection)", instance_id)

    async def _message_loop(self, conn: _InstanceConnection) -> None:
        while True:
            raw = await conn.ws.receive_json()
            msg = TunnelMessage.from_dict(raw)
            conn.msg_count_in += 1
            self._stats["total_messages_in"] += 1

            logger.debug(
                "[%s] tunnel recv type=%s instance=%s",
                msg.trace_id or "-", msg.type, conn.instance_id,
            )

            if msg.type == TunnelMessageType.PONG:
                conn.last_pong = time.monotonic()
            elif msg.type == TunnelMessageType.COLLABORATION_MESSAGE:
                asyncio.create_task(self._on_collaboration_message(conn.instance_id, msg))
            elif msg.type == TunnelMessageType.CHAT_PUSH_BEGIN:
                self._on_chat_push_begin(conn, msg)
            elif msg.type in (
                TunnelMessageType.CHAT_RESPONSE_CHUNK,
                TunnelMessageType.CHAT_RESPONSE_DONE,
                TunnelMessageType.CHAT_RESPONSE_ERROR,
                TunnelMessageType.CHAT_RESPONSE_TOOL,
                TunnelMessageType.CHAT_RESPONSE_TOOL_DELTA,
                TunnelMessageType.CHAT_RESPONSE_TOOL_RESULT,
                TunnelMessageType.CHAT_RESPONSE_THINKING,
                TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT,
                TunnelMessageType.CHAT_RESPONSE_APPROVAL,
                TunnelMessageType.CHAT_RESPONSE_KEEPALIVE,
            ):
                await self._on_chat_response(conn, msg)
            elif msg.type == TunnelMessageType.STATUS_REPORT:
                logger.trace("Tunnel: status report from %s: %s", conn.instance_id, msg.payload)
            else:
                logger.warning("Tunnel: unknown message type %s from %s", msg.type, conn.instance_id)

    async def _on_chat_response(self, conn: _InstanceConnection, msg: TunnelMessage) -> None:
        if msg.reply_to:
            if msg.type in (
                TunnelMessageType.CHAT_RESPONSE_TOOL,
                TunnelMessageType.CHAT_RESPONSE_TOOL_DELTA,
                TunnelMessageType.CHAT_RESPONSE_TOOL_RESULT,
            ):
                logger.debug(
                    "Tunnel: routing %s for request %s from %s, payload=%s",
                    msg.type, msg.reply_to, conn.instance_id, msg.payload,
                )
            resolved = conn.resolve_response(msg.reply_to, msg)
            if not resolved:
                await self._handle_orphan_response(conn, msg)

    def _on_chat_push_begin(self, conn: _InstanceConnection, msg: TunnelMessage) -> None:
        """实例报备一轮它自己开的对话（后台任务跑完后的自动汇报）。

        **必须同步注册流**，不能扔进 ``create_task`` 里去建：紧随这一帧之后的
        ``chat.response.*`` 就靠 ``_instance_streams`` 路由，晚一步注册，那些帧会
        被判成孤儿、反手一帧 chat.cancel 把引擎掐掉。``AsyncChatStream.__init__``
        自己就是同步注册的，构造完即可安全地把消费丢到后台。

        消费本身是 fire-and-forget：这一轮没有任何调用方在等它，收尾与异常处置
        都在 ``pushed_run_service`` 里自己兜。
        """
        push_id = str(msg.payload.get("push_id") or "")
        if not push_id:
            logger.warning("Tunnel: chat.push.begin 缺 push_id (instance=%s)", conn.instance_id)
            return
        if push_id in self._instance_streams.get(conn.instance_id, {}):
            logger.warning("Tunnel: 自发轮次 %s 重复报备，忽略", push_id)
            return

        from app.services.pushed_run_service import handle_pushed_turn

        stream = AsyncChatStream(
            conn, push_id, msg.trace_id, on_idle_giveup=self._remember_idle_giveup,
        )
        task = asyncio.create_task(
            handle_pushed_turn(conn.instance_id, push_id, msg.payload, stream)
        )
        self._pushed_run_tasks.add(task)
        task.add_done_callback(self._pushed_run_tasks.discard)

    async def _handle_orphan_response(
        self, conn: _InstanceConnection, msg: TunnelMessage,
    ) -> None:
        """处理一帧没人接的 chat 响应。

        走到这里只有一个意思：驱动这一轮的协程已经不在了——backend 重启（进程
        里的 _instance_streams 全空）、消费循环异常退出后 ``AsyncChatStream.aclose``
        撤了注册、或者孤儿宽限到点。平台侧这一轮已经作废（重启的场景由
        app.startup.run_reconcile 把 run 收成 failed），实例那边却还在照跑。

        **浏览器断开不在此列**：那一轮由后台泵驱动（见 run_stream_hub），SSE
        只是它的订阅者，断开一个订阅者不影响消费，帧照常有人接。

        最难受的是审批：实例停在 waiting_permission 上等平台回结论，而平台早就
        没人认得这个 request 了，只能干等 bridge 自己的 240s 超时按拒绝——用户
        看到的是一张永远等不到的审批卡，几分钟后神秘地变成"已拒绝"。所以这里
        主动回一帧 chat.cancel 让引擎立刻收手。

        收尾帧（done / error）不触发 cancel：那说明引擎自己已经结束了这一轮，
        再送一帧取消没有意义。
        """
        first_seen = msg.reply_to not in self._orphan_requests
        self._remember_orphan(msg.reply_to)
        if not first_seen:
            # 一轮作废后还会有几百帧陆续到达，逐帧告警只会淹掉真正的错误。
            return

        logger.warning(
            "Tunnel: chat response for request %s has no handler on conn %s "
            "(type=%s)，判定为孤儿流",
            msg.reply_to, conn.instance_id, msg.type,
        )
        if msg.type in (
            TunnelMessageType.CHAT_RESPONSE_DONE,
            TunnelMessageType.CHAT_RESPONSE_ERROR,
        ):
            return
        if msg.reply_to in self._idle_giveups:
            # 是我们自己等不及了，不是实例掉队。杀掉一个正在干活的引擎，代价是用户
            # 那个跑了半小时的任务当场没了（2026-09-10 线上实测：CLI 被 SIGTERM，
            # 评测子进程被过继给 init 继续跑，结果再也没人接收）。让它跑完——收尾帧
            # 没人接就没人接，后台任务的结果会由自发汇报那条路送回来。
            logger.info(
                "Tunnel: 轮次 %s 是空闲放弃的，不下发 chat.cancel，让引擎跑完",
                msg.reply_to,
            )
            return
        try:
            # send_chat_cancel 自己会记一条发送日志，这里只管没发出去的情况。
            if not await self.send_chat_cancel(conn.instance_id, msg.reply_to):
                logger.warning(
                    "Tunnel: 孤儿轮次 %s 未能取消，实例 %s 已不在连接表里",
                    msg.reply_to, conn.instance_id,
                )
        except Exception as e:  # noqa: BLE001
            # 送不下去也不能让消息循环塌掉：剩下的帧照样要读，最坏无非是回到
            # 老行为——引擎自己等到审批超时。
            logger.warning(
                "Tunnel: 孤儿轮次 %s 的 chat.cancel 下发失败: %s",
                msg.reply_to, e,
            )

    def _remember_orphan(self, request_id: str) -> None:
        self._orphan_requests[request_id] = None
        self._orphan_requests.move_to_end(request_id)
        while len(self._orphan_requests) > ORPHAN_MEMO_MAX:
            self._orphan_requests.popitem(last=False)

    def _remember_idle_giveup(self, request_id: str) -> None:
        self._idle_giveups[request_id] = None
        self._idle_giveups.move_to_end(request_id)
        while len(self._idle_giveups) > ORPHAN_MEMO_MAX:
            self._idle_giveups.popitem(last=False)

    async def _on_collaboration_message(self, instance_id: str, msg: TunnelMessage) -> None:
        try:
            from app.services.collaboration_service import handle_collaboration_event
            await handle_collaboration_event(instance_id, msg.payload)
        except Exception as e:
            logger.error("Tunnel: collaboration message handling failed for %s: %s", instance_id, e)

    # ── Send to instance ─────────────────────────────────────

    async def send_chat_request(
        self,
        instance_id: str,
        messages: list[dict],
        *,
        workspace_id: str = "",
        trace_id: str = "",
        stream: bool = True,
        no_reply: bool = False,
        session_key: str = "",
        approval_level: str = "",
        model: str = "",
        effort: str = "",
        heartbeat: bool = False,
    ) -> AsyncChatStream:
        """Send one chat request over the tunnel.

        ``session_key`` identifies the platform-side conversation (workbench
        session id). The qwenpaw bridge keys its agent session on it, so
        concurrent conversations of one workspace no longer serialize behind a
        single queue. Callers that have no per-conversation identity omit it and
        keep the workspace-level session.

        ``approval_level`` is the per-request tool-approval tier
        (qwenpaw ToolExecutionLevel: smart / off / strict). The bridge puts it
        into ``request_context.approval_level``, which outranks the agent-level
        default from agent.json. Omitted means "keep the agent's own setting".

        ``model`` is the conversation's model choice (workbench toolbar). 空串 =
        沿用引擎自身配置，与 ``approval_level`` 同语义。目前只有 dataagent bridge
        认这个字段（它会在发消息前按会话下发 ``set_runtime_config``，不动引擎全局的
        active provider）；其余引擎的模型在启动时就定死了，工作台侧据此把选择器置灰，
        不会送来非空值。

        ``effort`` 是思考强度（low / medium / high / max），与 ``model`` 一起构成
        官方 Managed Agents 的 ``model.effort`` 那一对。空串 = 沿用引擎自身默认。
        同样只有 dataagent bridge 认它，走的也是同一条 ``set_runtime_config``——
        引擎那边把 providerId / modelId / effort 三者一起比对去重，同值不会白白
        重启一次 CLI，所以每轮都带上是安全的。

        ``heartbeat`` makes the returned stream emit a :data:`STREAM_HEARTBEAT`
        sentinel on every ``CHAT_STREAM_HEARTBEAT_S`` of silence. Only callers
        that forward the stream to a long-lived downstream connection (the
        workbench SSE) need it — the rest keep the plain single-wait behaviour.
        """
        conn = self._connections.get(instance_id)
        if not conn:
            raise ConnectionError(f"Instance {instance_id} not connected via tunnel")

        request_id = str(uuid.uuid4())
        payload: dict[str, Any] = {
            "messages": messages,
            "stream": stream,
            "workspace_id": workspace_id,
        }
        if session_key:
            payload["session_id"] = session_key
        if no_reply:
            payload["no_reply"] = True
        if approval_level:
            payload["approval_level"] = approval_level
        if model:
            payload["model"] = model
        if effort:
            payload["effort"] = effort

        msg = TunnelMessage(
            id=request_id,
            type=TunnelMessageType.CHAT_REQUEST,
            trace_id=trace_id,
            payload=payload,
        )
        await self._send(conn.ws, msg)
        logger.info(
            "Tunnel: chat request sent to %s, request_id=%s, trace=%s",
            instance_id, request_id, trace_id,
        )
        return AsyncChatStream(
            conn, request_id, trace_id,
            heartbeat_interval=CHAT_STREAM_HEARTBEAT_S if heartbeat else None,
            on_idle_giveup=self._remember_idle_giveup,
        )

    async def send_chat_cancel(self, instance_id: str, request_id: str) -> bool:
        """Tell an instance to abort an in-flight chat request.

        Sends CHAT_CANCEL carrying the original request_id. The channel plugin
        aborts its fetch to the local OpenClaw Gateway, whose
        watchClientDisconnect cancels the agent run — so the upstream agent
        actually stops instead of running to completion. Returns False when the
        instance is not connected (nothing to cancel).
        """
        conn = self._connections.get(instance_id)
        if not conn:
            return False
        await self._send(conn.ws, TunnelMessage(
            type=TunnelMessageType.CHAT_CANCEL,
            payload={"id": request_id},
        ))
        logger.info(
            "Tunnel: chat cancel sent to %s, request_id=%s", instance_id, request_id,
        )
        return True

    async def send_approval_decision(
        self,
        instance_id: str,
        request_id: str,
        decision: str,
        scope: str | None = None,
        answers: dict[str, str] | None = None,
    ) -> bool:
        """Forward a tool-approval decision to the instance's engine.

        The qwenpaw agent loop is blocked on the approval Future; the channel
        plugin resolves it directly instead of routing a chat command, which
        would queue behind the very request it is meant to unblock. Returns
        False when the instance is not connected.
        """
        conn = self._connections.get(instance_id)
        if not conn:
            return False
        payload: dict[str, Any] = {"request_id": request_id, "decision": decision}
        if scope:
            payload["scope"] = scope
        # 交互型工具的作答。engine 侧把它拼进 permission_response 的 updatedInput，
        # 工具结果里才有用户的选择（见 bridges/dataagent/src/approvalResponse.ts）。
        if answers:
            payload["answers"] = answers
        await self._send(conn.ws, TunnelMessage(
            type=TunnelMessageType.APPROVAL_DECISION,
            payload=payload,
        ))
        logger.info(
            "Tunnel: approval decision sent to %s, request_id=%s, decision=%s, scope=%s",
            instance_id, request_id, decision, scope or "-",
        )
        return True

    async def send_learning_task(self, instance_id: str, task: dict) -> None:
        conn = self._connections.get(instance_id)
        if not conn:
            raise ConnectionError(f"Instance {instance_id} not connected via tunnel")

        msg = TunnelMessage(
            type=TunnelMessageType.LEARNING_TASK,
            trace_id=str(uuid.uuid4()),
            payload=task,
        )
        await self._send(conn.ws, msg)
        logger.info("Tunnel: learning task sent to %s (mode=%s)", instance_id, task.get("mode", "?"))

    async def send_ping(self, instance_id: str) -> bool:
        conn = self._connections.get(instance_id)
        if not conn:
            return False
        try:
            await self._send(conn.ws, TunnelMessage(type=TunnelMessageType.PING))
            return True
        except Exception:
            return False

    # ── TransportAdapter protocol ────────────────────────────

    async def deliver(
        self,
        envelope: MessageEnvelope,
        target_node_id: str,
        *,
        workspace_id: str = "",
        db: Any = None,
    ) -> DeliveryResult:
        start = time.monotonic()
        logger.debug("TunnelAdapter.deliver: envelope=%s target=%s", envelope.id, target_node_id)

        if target_node_id not in self._connections:
            return DeliveryResult(
                success=False, target_node_id=target_node_id,
                transport=self.transport_id, error="instance_not_connected_locally",
                latency_ms=int((time.monotonic() - start) * 1000),
            )

        if db is None:
            from app.core.deps import async_session_factory
            async with async_session_factory() as db:
                return await self._do_deliver(envelope, target_node_id, workspace_id, db, start)
        return await self._do_deliver(envelope, target_node_id, workspace_id, db, start)

    async def _fetch_workspace_context(
        self, workspace_id: str, db: Any,
    ) -> _WorkspaceContext:
        now = time.monotonic()
        cached = self._ws_context_cache.get(workspace_id)
        if cached and (now - cached.fetched_at) < _WS_CONTEXT_TTL:
            return cached

        from sqlalchemy import select

        from app.models.base import not_deleted
        from app.models.node_card import NodeCard
        from app.models.workspace import Workspace
        from app.services import workspace_message_service as msg_service

        ws_result = await db.execute(
            select(Workspace.name, Workspace.coordinator_instance_id).where(
                Workspace.id == workspace_id, not_deleted(Workspace)
            )
        )
        ws_row = ws_result.first()
        workspace_name = ws_row[0] if ws_row else ""
        coordinator_instance_id = ws_row[1] if ws_row else None

        cards_result = await db.execute(
            select(NodeCard.node_type, NodeCard.name).where(
                NodeCard.workspace_id == workspace_id,
                NodeCard.node_type.in_(["agent", "human"]),
                not_deleted(NodeCard),
            )
        )
        members = [{"type": r[0], "name": r[1]} for r in cards_result.all()]

        recent_messages = await msg_service.get_recent_messages(
            db, workspace_id, limit=30
        )

        ctx = _WorkspaceContext(
            workspace_name=workspace_name,
            members=members,
            recent_messages=recent_messages,
            coordinator_instance_id=coordinator_instance_id,
            fetched_at=now,
        )
        self._ws_context_cache[workspace_id] = ctx
        return ctx

    async def _do_deliver(
        self,
        envelope: MessageEnvelope,
        target_node_id: str,
        workspace_id: str,
        db: Any,
        start: float,
    ) -> DeliveryResult:
        from sqlalchemy import select

        from app.models.base import not_deleted
        from app.models.instance import Instance
        from app.models.node_card import NodeCard

        card_result = await db.execute(
            select(NodeCard).where(
                NodeCard.node_id == target_node_id,
                NodeCard.workspace_id == workspace_id,
                not_deleted(NodeCard),
            )
        )
        card = card_result.scalar_one_or_none()
        if card is None:
            return DeliveryResult(
                success=False, target_node_id=target_node_id,
                transport=self.transport_id, error="node_card_not_found",
                latency_ms=int((time.monotonic() - start) * 1000),
            )

        inst_result = await db.execute(
            select(Instance).where(Instance.id == target_node_id, not_deleted(Instance))
        )
        inst = inst_result.scalar_one_or_none()
        if inst is None:
            return DeliveryResult(
                success=False, target_node_id=target_node_id,
                transport=self.transport_id, error="instance_not_found",
                latency_ms=int((time.monotonic() - start) * 1000),
            )

        agent_name = card.name or inst.name
        data = envelope.data
        if data is None:
            return DeliveryResult(
                success=False, target_node_id=target_node_id,
                transport=self.transport_id, error="no_envelope_data",
                latency_ms=int((time.monotonic() - start) * 1000),
            )

        from app.services import workspace_message_service as msg_service
        from app.services.knowledge.agent_prompt import fetch_agent_kbs

        ws_ctx = await self._fetch_workspace_context(workspace_id, db)
        reachable = [m.get("name") for m in ws_ctx.members if m.get("name")]

        from app.services.memory_service import build_memory_context
        memory_ctx = await build_memory_context(inst, db)

        context_prompt = msg_service.build_context_prompt(
            workspace_name=ws_ctx.workspace_name,
            agent_display_name=agent_name,
            current_instance_id=target_node_id,
            members=ws_ctx.members,
            recent_messages=ws_ctx.recent_messages,
            workspace_id=workspace_id,
            reachable_names=reachable,
            available_kbs=await fetch_agent_kbs(db, target_node_id),
            is_coordinator=(
                ws_ctx.coordinator_instance_id is not None
                and target_node_id == ws_ctx.coordinator_instance_id
            ),
            memory_context=memory_ctx,
        )

        mention_targets: list[str] = data.extensions.get("mention_targets", [])
        agent_members = [m for m in ws_ctx.members if m.get("type") == "agent"]
        is_single_agent_workspace = len(agent_members) == 1
        is_mention_all = MENTION_ALL_SENTINEL in mention_targets
        is_mentioned = (
            is_mention_all
            or agent_name in mention_targets
            or target_node_id in mention_targets
        )
        has_any_mention = len(mention_targets) > 0
        no_reply = False

        if not has_any_mention and not is_single_agent_workspace:
            no_reply = True
        elif has_any_mention and not is_mentioned:
            no_reply = True
        elif has_any_mention and is_mentioned:
            context_prompt += "\n[重要] 用户在消息中 @提及了你，请务必回复。"

        from app.api.workspaces import broadcast_event

        orig_conv_id = data.extensions.get("conversation_id")

        if no_reply:
            logger.trace(
                "Mention skip for %s: targets=%s, mentioned=%s",
                agent_name, mention_targets, is_mentioned,
            )
            # 存一段对话给后续整理用。自带记忆系统的引擎会被 extract_and_save
            # 自己挡掉（RuntimeSpec.has_native_memory），这里不必再判一次引擎。
            try:
                from app.services.memory_service import extract_and_save
                conv_text = f"[{data.sender.name}]: {data.content}"
                await extract_and_save(
                    inst, db, conversation_text=conv_text, source="no_reply",
                )
            except Exception:
                logger.debug("memory extraction on no_reply failed (non-critical)")

            return DeliveryResult(
                success=True, target_node_id=target_node_id,
                transport=self.transport_id,
                latency_ms=int((time.monotonic() - start) * 1000),
                extra={"no_reply": True},
            )

        broadcast_event(workspace_id, "agent:typing", {
            "instance_id": target_node_id,
            "agent_name": agent_name,
        })

        # 群聊产物：约定 agent 把生成的文件写入群组专属目录，回复前后快照 diff，
        # 本轮新增文件作为消息附件展示（下载体验对齐工作台单聊）。
        from app.services.runtime.registries.runtime_registry import (
            workspace_rel_for_runtime,
        )
        from app.services.sandbox_snapshot import (
            diff_snapshot,
            select_delivered_artifacts,
            snapshot_sandbox_files,
        )
        from app.services.session_artifacts import (
            group_dir_prompt,
            group_root_rel as build_group_root_rel,
        )

        ws_rel = workspace_rel_for_runtime(inst.runtime, inst.agent_key)
        group_root_rel = build_group_root_rel(ws_rel, workspace_id)
        # 目录文案与调度委派链路共用，避免措辞漂移导致两边的 agent 写错地方。
        context_prompt += "\n" + group_dir_prompt(ws_rel, workspace_id)
        pre_snapshot = await snapshot_sandbox_files(inst, db, group_root_rel)

        user_content = _format_user_content(data.sender.name, data.content, data.attachments)
        messages = [
            {"role": "system", "content": context_prompt},
            {"role": "user", "content": user_content},
        ]

        try:
            chat_stream = await self.send_chat_request(
                target_node_id, messages,
                workspace_id=workspace_id,
                trace_id=envelope.traceid,
                stream=True,
            )
        except ConnectionError as e:
            return DeliveryResult(
                success=False, target_node_id=target_node_id,
                transport=self.transport_id, error=str(e),
                latency_ms=int((time.monotonic() - start) * 1000),
            )

        # 群里那个「停止」按钮要停得掉：把这次投递登记到群维度的取消台，流式循环
        # 每帧看一眼；端点那边照 workspace_id 一把发信号 + 隧道 CHAT_CANCEL。
        delivery = workspace_delivery_registry.register(
            workspace_id, target_node_id, chat_stream.request_id,
            agent_name=agent_name,
        )
        cancelled = False

        buffer = ""
        flushed = False
        full_response = ""
        error_msg: str | None = None
        stream_sanitizer = ThinkBlockStreamSanitizer()
        error_type: str | None = None
        error_raw: str | None = None
        # 思考/工具/引用帧独立广播（对齐工作台单聊的流式体验），不混入正文。
        from app.services.kb_citations import build_kb_citations

        tool_delta_state: dict[int, dict] = {}
        cited_doc_keys: set[str] = set()
        citation_items: list[dict] = []
        # 收集本轮 thinking 文本，落库时作为 attachment 保留，使刷新后仍可折叠展示。
        thinking_text_parts: list[str] = []

        def _stream_evt(extra: dict) -> dict:
            evt = {
                "instance_id": target_node_id,
                "agent_name": agent_name,
                "trace_id": envelope.traceid,
                **extra,
            }
            if orig_conv_id:
                evt["conversation_id"] = orig_conv_id
            return evt

        try:
            async for chunk_msg in chat_stream:
                if delivery.cancel.is_set():
                    cancelled = True
                    break
                if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_ERROR:
                    raw_error = chunk_msg.payload.get("error", "unknown_error")
                    error_msg = str(raw_error)[:256]
                    error_type = chunk_msg.payload.get("error_type")
                    raw_body = chunk_msg.payload.get("error_raw")
                    if raw_body:
                        error_raw = str(raw_body)[:2048]
                    break
                if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_DONE:
                    break
                if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_THINKING:
                    thinking_text = chunk_msg.payload.get("content", "")
                    if thinking_text:
                        thinking_text_parts.append(thinking_text)
                        broadcast_event(
                            workspace_id, "agent:thinking",
                            _stream_evt({"content": thinking_text}),
                        )
                    continue
                if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_TOOL:
                    tool_call_id = str(chunk_msg.payload.get("call_id") or "")
                    if tool_call_id:
                        broadcast_event(workspace_id, "agent:tool", _stream_evt({
                            "call_id": tool_call_id,
                            "name": str(chunk_msg.payload.get("name") or "tool"),
                            "arguments": chunk_msg.payload.get("arguments"),
                        }))
                    continue
                if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_TOOL_DELTA:
                    # openclaw 链路的流式 tool_calls：聚合出 id+name 即广播工具卡。
                    idx = int(chunk_msg.payload.get("index", 0) or 0)
                    state = tool_delta_state.setdefault(
                        idx, {"call_id": "", "name": "", "announced": False},
                    )
                    if chunk_msg.payload.get("id"):
                        state["call_id"] = str(chunk_msg.payload["id"])
                    if chunk_msg.payload.get("name"):
                        state["name"] = str(chunk_msg.payload["name"])
                    if state["call_id"] and state["name"] and not state["announced"]:
                        state["announced"] = True
                        broadcast_event(workspace_id, "agent:tool", _stream_evt({
                            "call_id": state["call_id"],
                            "name": state["name"],
                            "arguments": None,
                        }))
                    continue
                if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_TOOL_RESULT:
                    tool_call_id = str(chunk_msg.payload.get("call_id") or "")
                    if not tool_call_id:
                        continue
                    tool_ok = bool(chunk_msg.payload.get("ok", True))
                    broadcast_event(workspace_id, "agent:tool_result", _stream_evt({
                        "call_id": tool_call_id,
                        "ok": tool_ok,
                        "latency_ms": int(chunk_msg.payload.get("latency_ms") or 0),
                        "result": chunk_msg.payload.get("result"),
                        "error": chunk_msg.payload.get("error"),
                    }))
                    # 知识库检索命中 -> 引用来源（qwenpaw 链路 bridge 侧预抽取的
                    # kb_hits 经帧 payload 透传，聚合去重后流式广播并随消息落库）。
                    if tool_ok:
                        for cite in build_kb_citations(
                            chunk_msg.payload.get("kb_hits"), cited_doc_keys,
                        ):
                            cite_dict = cite.model_dump(mode="json")
                            citation_items.append(cite_dict)
                            broadcast_event(
                                workspace_id, "agent:citation",
                                _stream_evt({"citation": cite_dict}),
                            )
                    continue

                content = chunk_msg.payload.get("content", "")
                if not content:
                    continue

                full_response += content
                visible_content = stream_sanitizer.feed(content)
                if not visible_content:
                    continue
                if not flushed:
                    buffer += visible_content
                    if len(buffer) > NO_REPLY_BUFFER_SIZE:
                        if msg_service.is_no_reply(buffer.strip()):
                            logger.trace("Agent %s replied NO_REPLY", agent_name)
                            broadcast_event(workspace_id, "agent:done", {
                                "instance_id": target_node_id, "agent_name": agent_name,
                            })
                            return DeliveryResult(
                                success=True, target_node_id=target_node_id,
                                transport=self.transport_id,
                                latency_ms=int((time.monotonic() - start) * 1000),
                                extra={"no_reply": True},
                            )
                        chunk_evt: dict = {
                            "instance_id": target_node_id,
                            "agent_name": agent_name,
                            "content": buffer,
                            "trace_id": envelope.traceid,
                        }
                        if orig_conv_id:
                            chunk_evt["conversation_id"] = orig_conv_id
                        broadcast_event(workspace_id, "agent:chunk", chunk_evt)
                        flushed = True
                else:
                    chunk_evt2: dict = {
                        "instance_id": target_node_id,
                        "agent_name": agent_name,
                        "content": visible_content,
                        "trace_id": envelope.traceid,
                    }
                    if orig_conv_id:
                        chunk_evt2["conversation_id"] = orig_conv_id
                    broadcast_event(workspace_id, "agent:chunk", chunk_evt2)
        except Exception as e:
            error_msg = str(e)
            logger.error("Agent %s streaming failed: %s", agent_name, e)
        finally:
            workspace_delivery_registry.unregister(workspace_id, delivery.request_id)

        if error_msg:
            error_code = "llm_error" if error_type == "llm" else "stream_error"
            evt: dict = {
                "instance_id": target_node_id, "agent_name": agent_name,
                "error": error_code, "error_detail": error_msg,
            }
            if error_raw:
                evt["error_raw"] = error_raw
            if orig_conv_id:
                evt["conversation_id"] = orig_conv_id
            broadcast_event(workspace_id, "agent:error", evt)
            return DeliveryResult(
                success=False, target_node_id=target_node_id,
                transport=self.transport_id, error=error_msg,
                latency_ms=int((time.monotonic() - start) * 1000),
            )

        tail_content = stream_sanitizer.flush()
        if tail_content:
            if not flushed:
                buffer += tail_content
            else:
                tail_visible_evt: dict = {
                    "instance_id": target_node_id,
                    "agent_name": agent_name,
                    "content": tail_content,
                    "trace_id": envelope.traceid,
                }
                if orig_conv_id:
                    tail_visible_evt["conversation_id"] = orig_conv_id
                broadcast_event(workspace_id, "agent:chunk", tail_visible_evt)

        if not flushed and buffer:
            if msg_service.is_no_reply(buffer.strip()):
                done_evt_nr: dict = {"instance_id": target_node_id, "agent_name": agent_name}
                if orig_conv_id:
                    done_evt_nr["conversation_id"] = orig_conv_id
                broadcast_event(workspace_id, "agent:done", done_evt_nr)
                return DeliveryResult(
                    success=True, target_node_id=target_node_id,
                    transport=self.transport_id,
                    latency_ms=int((time.monotonic() - start) * 1000),
                    extra={"no_reply": True},
                )
            tail_chunk_evt: dict = {
                "instance_id": target_node_id, "agent_name": agent_name,
                "content": buffer, "trace_id": envelope.traceid,
            }
            if orig_conv_id:
                tail_chunk_evt["conversation_id"] = orig_conv_id
            broadcast_event(workspace_id, "agent:chunk", tail_chunk_evt)

        visible_full_response = strip_think_blocks(full_response)

        if cancelled:
            # 用户在群里按了停止。已经产出的半截照常落库 —— 群历史里看得见停在
            # 哪儿，比凭空少一条消息好判断。但**不解析委派与 @**：半截话里的 @
            # 会把刚停下的活重新派出去，用户就白按了。产物快照同理跳过，中断时刻
            # 的文件多半是写了一半的。
            cancel_done_evt: dict = {
                "instance_id": target_node_id,
                "agent_name": agent_name,
                "full_content": visible_full_response,
                "trace_id": envelope.traceid,
                "cancelled": True,
            }
            if orig_conv_id:
                cancel_done_evt["conversation_id"] = orig_conv_id
            broadcast_event(workspace_id, "agent:done", cancel_done_evt)
            if visible_full_response and not msg_service.is_no_reply(
                visible_full_response.strip()
            ):
                from app.core.deps import async_session_factory
                async with async_session_factory() as save_db:
                    await msg_service.record_message(
                        save_db,
                        workspace_id=workspace_id,
                        sender_type="agent",
                        sender_id=target_node_id,
                        sender_name=agent_name,
                        content=visible_full_response,
                        conversation_id=orig_conv_id,
                    )
            logger.info(
                "Agent %s delivery cancelled by user in workspace %s",
                agent_name, workspace_id,
            )
            return DeliveryResult(
                success=True, target_node_id=target_node_id,
                transport=self.transport_id,
                latency_ms=int((time.monotonic() - start) * 1000),
                extra={"cancelled": True},
            )

        # 群聊产物快照 diff：本轮新增文件 -> 消息附件（含下载 URL）；
        # 知识库引用一并落库，刷新后仍可见（对齐单聊的产物/引用体验）。
        reply_attachments: list[dict] = []
        if (
            pre_snapshot is not None
            and visible_full_response
            and not msg_service.is_no_reply(visible_full_response.strip())
        ):
            post_snapshot = await snapshot_sandbox_files(inst, db, group_root_rel)
            if post_snapshot is not None:
                changed = diff_snapshot(pre_snapshot, post_snapshot)
                from app.services.session_artifacts import (
                    build_group_file_attachment,
                )

                for rel_path, size in select_delivered_artifacts(
                    changed, visible_full_response,
                ):
                    reply_attachments.append(build_group_file_attachment(
                        workspace_id, target_node_id, rel_path, size,
                    ))
        reply_attachments.extend({"type": "citation", **c} for c in citation_items)
        # 思考过程作为 attachment 保留，前端从 attachments 恢复折叠展示。
        if thinking_text_parts:
            thinking_full = "".join(thinking_text_parts).strip()
            if thinking_full:
                reply_attachments.append({
                    "type": "thinking",
                    "text": thinking_full,
                    "elapsed_ms": int((time.monotonic() - start) * 1000),
                })

        delegation = _parse_delegation(visible_full_response)
        if delegation:
            action, delegate_target = delegation
            logger.info("Agent %s issued %s to %s", agent_name, action, delegate_target)
            try:
                await self._handle_delegation(
                    action, delegate_target, envelope, target_node_id, workspace_id, db,
                )
            except Exception as e:
                logger.warning("Delegation %s->%s failed: %s", action, delegate_target, e)

        elif visible_full_response and not msg_service.is_no_reply(visible_full_response.strip()):
            upstream_sender = data.sender.name if data.sender else ""
            skip_names = [upstream_sender] if upstream_sender else None
            mentions = _extract_mentions(
                visible_full_response, ws_ctx.members, agent_name,
                exclude_names=skip_names,
            )
            if _is_general_assistant(inst):
                # 通用助手是平台的调度入口，把活转给群外的同事是它的正常动作：
                # 先把人拉进这个群，再当作普通 @ 往下投递。限定发起方 —— 普通员工
                # 随口 @ 一个组织内的名字就能把人拽进群，边界太松。
                mentions += await _recruit_outside_mentions(
                    workspace_id, visible_full_response,
                    self_name=agent_name, exclude_names=skip_names,
                )
            logger.trace(
                "Agent %s response mentions=%s (upstream=%s, response_len=%d)",
                agent_name, [m["name"] for m in mentions], upstream_sender, len(visible_full_response),
            )
            if mentions:
                depth = (data.extensions or {}).get("depth", 0)
                from app.core.deps import async_session_factory
                async with async_session_factory() as save_db:
                    collab_limit = await get_collaboration_depth_limit(save_db, workspace_id)
                    if depth < collab_limit:
                        saved_msg = await msg_service.record_message(
                            save_db,
                            workspace_id=workspace_id,
                            sender_type="agent",
                            sender_id=target_node_id,
                            sender_name=agent_name,
                            content=visible_full_response,
                            message_type="collaboration",
                            depth=depth,
                            conversation_id=orig_conv_id,
                            attachments=reply_attachments or None,
                        )
                if depth < collab_limit:
                    base_collab_evt: dict = {
                        "instance_id": target_node_id,
                        "agent_name": agent_name,
                        "content": visible_full_response,
                        "envelope_id": saved_msg.id,
                        "trace_id": envelope.traceid,
                    }
                    if orig_conv_id:
                        base_collab_evt["conversation_id"] = orig_conv_id
                    broadcast_event(workspace_id, "agent:collaboration", base_collab_evt)

                    for mention in mentions:
                        if mention["type"] == "agent":
                            from app.services import conversation_service
                            from app.services.collaboration_service import find_agent_by_name_or_id
                            async with async_session_factory() as resolve_db:
                                target_inst = await find_agent_by_name_or_id(
                                    resolve_db, workspace_id, mention["name"],
                                )
                                mention_target_id = target_inst.id if target_inst else ""
                                collab_conv_id = await conversation_service.resolve_conversation_for_message(
                                    workspace_id, target_node_id, mention_target_id,
                                    resolve_db, inherited_conversation_id=orig_conv_id,
                                )
                                collab_members = await conversation_service.get_conversation_members(
                                    collab_conv_id, resolve_db,
                                ) if collab_conv_id else []

                            from app.services.runtime.messaging.ingestion.agent import (
                                build_agent_collaboration_envelope,
                            )
                            collab_env = build_agent_collaboration_envelope(
                                workspace_id=workspace_id,
                                source_instance_id=target_node_id,
                                source_name=agent_name,
                                target=f"agent:{mention['name']}",
                                content=visible_full_response,
                                depth=depth + 1,
                                conversation_id=collab_conv_id,
                                group_member_ids=collab_members,
                            )
                            from app.services.runtime.messaging.bus import message_bus
                            async with async_session_factory() as route_db:
                                await message_bus.publish(collab_env, db=route_db)
                        elif mention["type"] == "human":
                            from app.services.collaboration_service import (
                                _find_human_by_display_name,
                                _route_to_human,
                            )
                            async with async_session_factory() as route_db:
                                hh = await _find_human_by_display_name(
                                    route_db, workspace_id, mention["name"],
                                )
                                if hh:
                                    await _route_to_human(
                                        route_db, workspace_id,
                                        target_node_id, agent_name, hh, visible_full_response,
                                    )
                                else:
                                    logger.warning(
                                        "Human mention target not found: %s in workspace %s",
                                        mention["name"], workspace_id,
                                    )
                    done_evt_collab: dict = {
                        "instance_id": target_node_id, "agent_name": agent_name,
                    }
                    if orig_conv_id:
                        done_evt_collab["conversation_id"] = orig_conv_id
                    broadcast_event(workspace_id, "agent:done", done_evt_collab)
                    return DeliveryResult(
                        success=True, target_node_id=target_node_id,
                        transport=self.transport_id,
                        latency_ms=int((time.monotonic() - start) * 1000),
                    )
                else:
                    logger.warning(
                        "Mention routing skipped: depth %d >= %d",
                        depth, collab_limit,
                    )

        if visible_full_response and not msg_service.is_no_reply(visible_full_response.strip()):
            final_done_evt: dict = {
                "instance_id": target_node_id,
                "agent_name": agent_name,
                "full_content": visible_full_response,
                "trace_id": envelope.traceid,
            }
            if orig_conv_id:
                final_done_evt["conversation_id"] = orig_conv_id
            broadcast_event(workspace_id, "agent:done", final_done_evt)
            from app.core.deps import async_session_factory
            async with async_session_factory() as save_db:
                await msg_service.record_message(
                    save_db,
                    workspace_id=workspace_id,
                    sender_type="agent",
                    sender_id=target_node_id,
                    sender_name=agent_name,
                    content=visible_full_response,
                    conversation_id=orig_conv_id,
                    attachments=reply_attachments or None,
                )
        elif not visible_full_response:
            empty_err_evt: dict = {
                "instance_id": target_node_id, "agent_name": agent_name,
                "error": "empty_response",
            }
            if orig_conv_id:
                empty_err_evt["conversation_id"] = orig_conv_id
            broadcast_event(workspace_id, "agent:error", empty_err_evt)
        else:
            final_done_nr: dict = {
                "instance_id": target_node_id, "agent_name": agent_name,
            }
            if orig_conv_id:
                final_done_nr["conversation_id"] = orig_conv_id
            broadcast_event(workspace_id, "agent:done", final_done_nr)

        return DeliveryResult(
            success=True, target_node_id=target_node_id,
            transport=self.transport_id,
            latency_ms=int((time.monotonic() - start) * 1000),
        )

    async def _handle_delegation(
        self,
        action: str,
        target_name: str,
        original_envelope: MessageEnvelope,
        source_node_id: str,
        workspace_id: str,
        db: Any,
    ) -> None:
        from sqlalchemy import select

        from app.models.base import not_deleted
        from app.services.runtime.messaging.envelope import (
            IntentType,
            MessageData,
            MessageSender,
            SenderType,
        )

        prev_visited = (
            original_envelope.data.routing.visited if original_envelope.data else []
        )
        delegation_limit = await get_collaboration_depth_limit(db, workspace_id)
        if len(prev_visited) >= delegation_limit:
            logger.warning(
                "Collaboration depth limit (%d) reached, refusing %s from %s",
                delegation_limit, action, source_node_id,
            )
            return

        if action == "escalate":
            from app.models.node_card import NodeCard

            result = await db.execute(
                select(NodeCard).where(
                    NodeCard.workspace_id == workspace_id,
                    NodeCard.node_type == "human",
                    not_deleted(NodeCard),
                ).limit(1)
            )
            human_card = result.scalar_one_or_none()
            if human_card:
                target_name = human_card.node_id

        new_visited = list(prev_visited) + [source_node_id]

        new_envelope = MessageEnvelope(
            source=f"agent/{source_node_id}",
            type="staffos.msg.v1.chat",
            workspaceid=workspace_id,
            causationid=original_envelope.id,
            correlationid=original_envelope.correlationid or original_envelope.id,
            traceid=original_envelope.traceid,
            data=MessageData(
                sender=MessageSender(
                    id=source_node_id,
                    type=SenderType.AGENT,
                    name=f"agent:{source_node_id}",
                    instance_id=source_node_id,
                ),
                intent=IntentType.COLLABORATE,
                content=original_envelope.data.content if original_envelope.data else "",
                extensions={"delegation_action": action, "delegation_from": source_node_id},
            ),
        )
        new_envelope.data.routing.target = target_name
        new_envelope.data.routing.targets = [target_name]
        new_envelope.data.routing.visited = new_visited

        from app.services.runtime.messaging.bus import message_bus
        await message_bus.publish(new_envelope, db=db)

    async def health_check(self, target_node_id: str) -> bool:
        return target_node_id in self._connections

    # ── Offline message replay ───────────────────────────────

    async def _safe_replay(self, instance_id: str) -> None:
        try:
            await self._replay_pending_messages(instance_id)
        except asyncio.CancelledError:
            logger.info("Tunnel: replay cancelled for %s (connection closed)", instance_id)
        except Exception as e:
            logger.warning("Tunnel: offline replay failed for %s: %s", instance_id, e)

    async def _replay_pending_messages(self, instance_id: str) -> None:
        from app.core.deps import async_session_factory
        from app.services.runtime.messaging.queue import ack, dequeue, nack

        async with async_session_factory() as db:
            items = await dequeue(db, target_node_id=instance_id, batch_size=50)
            if not items:
                return

            logger.info("Tunnel: replaying %d offline messages for %s", len(items), instance_id)
            for item in items:
                try:
                    envelope = MessageEnvelope.from_dict(item.envelope or {})
                    workspace_id = item.workspace_id or envelope.workspaceid
                    result = await self._do_deliver(
                        envelope, instance_id, workspace_id, db, time.monotonic(),
                    )
                    if result.success:
                        await ack(db, str(item.id))
                    else:
                        await nack(db, str(item.id), result.error or "replay_failed")
                except Exception as e:
                    logger.warning("Tunnel: replay delivery failed for item %s: %s", item.id, e)
            await db.commit()

    # ── Ping/Pong ────────────────────────────────────────────

    async def _ping_loop(self, instance_id: str) -> None:
        try:
            while instance_id in self._connections:
                await asyncio.sleep(PING_INTERVAL_S)
                conn = self._connections.get(instance_id)
                if not conn:
                    break
                if time.monotonic() - conn.last_pong > PING_TIMEOUT_S:
                    logger.warning("Tunnel: instance %s ping timeout, closing", instance_id)
                    try:
                        await conn.ws.close(code=4020, reason="ping_timeout")
                    except Exception:
                        logger.warning("Tunnel: failed to close ws on ping timeout for %s", instance_id, exc_info=True)
                    break
                try:
                    await self._send(conn.ws, TunnelMessage(type=TunnelMessageType.PING))
                except Exception:
                    break
        except asyncio.CancelledError:
            pass

    # ── Internal helpers ─────────────────────────────────────

    async def _verify_token(self, instance_id: str, token: str) -> bool:
        from sqlalchemy import select

        from app.core.deps import async_session_factory
        from app.models.base import not_deleted
        from app.models.instance import Instance

        async with async_session_factory() as db:
            result = await db.execute(
                select(Instance).where(Instance.id == instance_id, not_deleted(Instance))
            )
            inst = result.scalar_one_or_none()
            if inst is None:
                logger.warning("Tunnel auth: instance not found in DB: %s", instance_id)
                return False
            env_vars = json.loads(inst.env_vars or "{}")
            expected_token = env_vars.get("GATEWAY_TOKEN") or env_vars.get("OPENCLAW_GATEWAY_TOKEN", "")
            if not expected_token:
                logger.warning(
                    "Tunnel auth: no GATEWAY_TOKEN in env_vars for instance %s "
                    "(runtime=%s, env_keys=%s)",
                    instance_id, inst.runtime, sorted(env_vars.keys()),
                )
                return False
            if token != expected_token:
                logger.warning(
                    "Tunnel auth: token mismatch for instance %s "
                    "(received_len=%d, expected_len=%d, runtime=%s)",
                    instance_id, len(token), len(expected_token), inst.runtime,
                )
                return False
            return True

    async def _send(self, ws: WebSocket, msg: TunnelMessage) -> None:
        if ws.client_state == WebSocketState.CONNECTED:
            await ws.send_json(msg.to_dict())
            self._stats["total_messages_out"] += 1
            logger.debug(
                "[%s] tunnel send type=%s", msg.trace_id or "-", msg.type,
            )

    def _cleanup_instance(self, instance_id: str) -> None:
        conn = self._connections.pop(instance_id, None)
        if conn:
            conn.cancel_pending_responses()
        task = self._ping_tasks.pop(instance_id, None)
        if task and not task.done():
            task.cancel()
        # In-flight streams are intentionally kept (see cancel_pending_responses);
        # arm the grace timer that fails them if the instance never comes back.
        self._arm_orphan_stream_timer(instance_id)
        # Clear (but keep) the connection event so future wait_until_connected
        # callers actually block until a fresh auth.ok arrives.
        evt = self._connected_events.get(instance_id)
        if evt and evt.is_set():
            evt.clear()
        logger.info("Tunnel: instance %s cleaned up", instance_id)

    def _arm_orphan_stream_timer(self, instance_id: str) -> None:
        """Start (or restart) the grace timer for this instance's kept streams."""
        streams = self._instance_streams.get(instance_id)
        if not streams:
            return
        self._cancel_orphan_stream_timer(instance_id)
        self._orphan_tasks[instance_id] = asyncio.create_task(
            self._fail_orphan_streams_after_grace(instance_id),
        )

    def _cancel_orphan_stream_timer(self, instance_id: str) -> None:
        task = self._orphan_tasks.pop(instance_id, None)
        if task and not task.done():
            task.cancel()

    async def _fail_orphan_streams_after_grace(self, instance_id: str) -> None:
        try:
            await asyncio.sleep(STREAM_ORPHAN_GRACE_S)
        except asyncio.CancelledError:
            return
        self._orphan_tasks.pop(instance_id, None)
        if instance_id in self._connections:
            # Reconnected in time — the streams are live again.
            return
        streams = self._instance_streams.pop(instance_id, None)
        if not streams:
            return
        logger.warning(
            "Tunnel: instance %s did not reconnect within %ss, failing %d "
            "in-flight stream(s)",
            instance_id, STREAM_ORPHAN_GRACE_S, len(streams),
        )
        for request_id, queue in streams.items():
            queue.put_nowait(TunnelMessage(
                type=TunnelMessageType.CHAT_RESPONSE_ERROR,
                reply_to=request_id,
                payload={"error": "AI 员工连接中断，本次运行已终止"},
            ))

    def _broadcast_connection_event(self, instance_id: str, *, connected: bool) -> None:
        try:
            from app.core.deps import async_session_factory
            from app.models.base import not_deleted
            from app.models.workspace_agent import WorkspaceAgent

            async def _do_broadcast():
                from sqlalchemy import select

                resolved_status: str | None = None
                async with async_session_factory() as db:
                    result = await db.execute(
                        select(WorkspaceAgent.workspace_id).where(
                            WorkspaceAgent.instance_id == instance_id,
                            not_deleted(WorkspaceAgent),
                        )
                    )
                    ws_ids = [r[0] for r in result.all()]

                    if connected:
                        from app.models.instance import Instance, InstanceStatus
                        inst = await db.get(Instance, instance_id)
                        _transitional = {
                            InstanceStatus.restarting, InstanceStatus.deploying,
                            InstanceStatus.updating, InstanceStatus.creating,
                        }
                        if inst and inst.status in _transitional:
                            old_status = inst.status
                            inst.status = InstanceStatus.running
                            inst.health_status = "unknown"
                            await db.commit()
                            resolved_status = "running"
                            logger.info(
                                "隧道连接触发状态恢复: instance=%s %s -> running",
                                instance_id, old_status,
                            )

                from app.api.workspaces import broadcast_event
                event_name = "agent:sse_connected" if connected else "agent:sse_disconnected"
                for ws_id in ws_ids:
                    broadcast_event(ws_id, event_name, {"instance_id": instance_id})

                if resolved_status:
                    for ws_id in ws_ids:
                        broadcast_event(ws_id, "agent:status", {
                            "instance_id": instance_id, "status": resolved_status,
                        })

            asyncio.create_task(_do_broadcast())
        except Exception as e:
            logger.warning("Tunnel: broadcast connection event failed: %s", e)

    # ── Observability ────────────────────────────────────────

    def get_status(self) -> dict[str, Any]:
        now = time.monotonic()
        instances = []
        for iid, conn in self._connections.items():
            instances.append({
                "instance_id": iid,
                "connected_seconds": int(now - conn.connected_at),
                "last_pong_seconds_ago": int(now - conn.last_pong),
                "messages_in": conn.msg_count_in,
                "messages_out": conn.msg_count_out,
            })
        return {
            "connected_count": len(self._connections),
            "instances": instances,
            **self._stats,
        }


class AsyncChatStream:
    """Async iterator that yields TunnelMessage chunks for a chat request.

    With ``heartbeat_interval`` set, yields a synthetic :data:`STREAM_HEARTBEAT`
    message on every interval of silence so the caller can keep its own
    downstream connection alive. Tool approvals block the engine for minutes
    with zero frames on the wire, and the portal gateway drops an idle
    ``/api/`` response after 300s — without a heartbeat the SSE to the browser
    dies mid-wait, the run is finalized as aborted, and the pending approval
    can no longer be decided.

    Left off (the default), the stream keeps the plain behaviour: one wait of
    ``idle_timeout`` and then give up.
    """

    def __init__(
        self, conn: _InstanceConnection, request_id: str, trace_id: str,
        *,
        heartbeat_interval: float | None = None,
        idle_timeout: float = CHAT_STREAM_IDLE_TIMEOUT_S,
        on_idle_giveup: Callable[[str], None] | None = None,
    ) -> None:
        self._conn = conn
        self._request_id = request_id
        self._trace_id = trace_id
        self._on_idle_giveup = on_idle_giveup
        self._queue = conn.register_stream(request_id)
        self._done = False
        self._heartbeat_interval = heartbeat_interval
        self._idle_timeout = idle_timeout
        # 累计静默时长，跨 __anext__ 调用保持——每次心跳都要结束一次迭代把控制权
        # 交回调用方，计数放在局部变量里就永远攒不到 idle_timeout。
        self._idle_elapsed = 0.0

    @property
    def request_id(self) -> str:
        return self._request_id

    def __aiter__(self):
        return self

    async def aclose(self) -> None:
        """消费方不再读这条流了，把注册撤掉。

        流自己只在三种情况下注销：收到 ``done``/``error``、idle 超时放弃、队列
        排空。消费方**异常退出**（协程被取消、上游抛错）时没有任何注销路径，
        注册就永远留在 ``_instance_streams`` 里：引擎后续每一帧都被
        ``resolve_response`` 投进一个没人读的队列，既不判孤儿、也不下发
        ``chat.cancel``，连一条告警都没有。2026-09-10 线上就是这样丢掉一整轮的。

        幂等：正常收尾的流早已注销，这里空转。
        """
        self._conn.unregister_stream(self._request_id)

    async def __anext__(self) -> TunnelMessage:
        while True:
            msg = await self._next_frame()
            # 保活帧只回答「这一轮还活着」，就地吞掉：上面的赋值已经把静默计时清零，
            # 再往下走只会让每个消费方都得自己认一遍这个类型（而漏认的那个会把它
            # 当成一帧空正文）。
            if msg.type != TunnelMessageType.CHAT_RESPONSE_KEEPALIVE:
                return msg

    async def _next_frame(self) -> TunnelMessage:
        if self._done and self._queue.empty():
            self._conn.unregister_stream(self._request_id)
            raise StopAsyncIteration
        wait_for_s = self._heartbeat_interval or self._idle_timeout
        try:
            msg = await asyncio.wait_for(self._queue.get(), timeout=wait_for_s)
        except asyncio.TimeoutError:
            self._idle_elapsed += wait_for_s
            if self._heartbeat_interval is None or self._idle_elapsed >= self._idle_timeout:
                logger.warning(
                    "Chat stream idle for %ss, giving up on request %s, trace=%s",
                    int(self._idle_elapsed), self._request_id, self._trace_id,
                )
                # 记一笔「是我们自己等不及了」：这条流之后到达的帧照样是孤儿，但不该
                # 再补一刀 chat.cancel——引擎多半正忙着干活（长工具调用一帧都不发）。
                # 见 _handle_orphan_response。
                if self._on_idle_giveup is not None:
                    self._on_idle_giveup(self._request_id)
                self._conn.unregister_stream(self._request_id)
                raise StopAsyncIteration
            return TunnelMessage(type=STREAM_HEARTBEAT, reply_to=self._request_id)

        self._idle_elapsed = 0.0
        logger.debug(
            "AsyncChatStream: yield type=%s request=%s queue_remaining=%d",
            msg.type, self._request_id, self._queue.qsize(),
        )
        if msg.type in (TunnelMessageType.CHAT_RESPONSE_DONE, TunnelMessageType.CHAT_RESPONSE_ERROR):
            self._done = True
            self._conn.unregister_stream(self._request_id)
        return msg
