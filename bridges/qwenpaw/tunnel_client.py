"""Core tunnel WebSocket client for the QwenPaw bridge.

Protocol-compatible port of ``staffos-tunnel-bridge``/``hermes-staffos-bridge``
clients: authenticates against the StaffOS tunnel, receives ``chat.request`` /
``learning.task`` messages and streams ``chat.response.*`` frames back.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Awaitable, Callable

if TYPE_CHECKING:
    from websockets.asyncio.client import ClientConnection

logger = logging.getLogger("qwenpaw_staffos_bridge")

RECONNECT_BASE_S = 1.0
RECONNECT_MAX_S = 30.0
PONG_TIMEOUT_S = 45.0
PING_CHECK_INTERVAL_S = 15.0

ChatRequestHandler = Callable[
    [str, str, list[dict[str, Any]], str, bool, str],
    Awaitable[None],
]
LearningTaskHandler = Callable[[dict[str, Any]], Awaitable[None]]
ApprovalDecisionHandler = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass
class TunnelCallbacks:
    on_auth_ok: Callable[[], None] | None = None
    on_auth_error: Callable[[str], None] | None = None
    on_close: Callable[[], None] | None = None
    on_reconnecting: Callable[[int], None] | None = None


def _derive_tunnel_url(api_url: str) -> str:
    url = api_url.rstrip("/")
    url = url.replace("https://", "wss://").replace("http://", "ws://")
    return f"{url}/tunnel/connect"


class TunnelClient:
    """Connect to the StaffOS tunnel and forward chat requests."""

    def __init__(
        self,
        *,
        url: str = "",
        api_url: str = "",
        instance_id: str = "",
        token: str = "",
        on_chat_request: ChatRequestHandler | None = None,
        on_learning_task: LearningTaskHandler | None = None,
        on_approval_decision: ApprovalDecisionHandler | None = None,
        callbacks: TunnelCallbacks | None = None,
    ) -> None:
        env_api_url = os.environ.get("STAFFOS_API_URL", "")
        tunnel_url = os.environ.get("STAFFOS_TUNNEL_URL", "")

        # ``api_url`` 来自 per-agent 的 agent.json，容器级环境变量只是兜底：共享宿主
        # 里每个客居 agent 的回连地址都写在自己的配置里，而 compose 托管的宿主容器
        # 根本没有 STAFFOS_* 环境变量（它没有后端签发的身份）。只认环境变量的话，
        # 那种容器里每个 agent 都会以 "missing config (url=MISSING)" 静默退出，
        # 表现为宿主在跑、智能体列表正常，但一个都连不上隧道、全部无法对话。
        resolved_api_url = api_url or env_api_url

        self._url = url or tunnel_url or (
            _derive_tunnel_url(resolved_api_url) if resolved_api_url else ""
        )
        self._api_url = resolved_api_url.rstrip("/") if resolved_api_url else ""
        self._instance_id = (
            instance_id
            or os.environ.get("STAFFOS_INSTANCE_ID", "")
        )
        self._token = token or os.environ.get("STAFFOS_TOKEN", "")
        self.on_chat_request = on_chat_request
        self.on_learning_task = on_learning_task
        self.on_approval_decision = on_approval_decision
        self._callbacks = callbacks or TunnelCallbacks()

        self._ws: ClientConnection | None = None
        self._closed = False
        self._reconnect_attempt = 0
        self._last_pong = time.monotonic()
        self._ping_task: asyncio.Task | None = None

    @property
    def instance_id(self) -> str:
        return self._instance_id

    @property
    def connected(self) -> bool:
        return self._ws is not None and self._ws.protocol.state.name == "OPEN"

    async def run_forever(self) -> None:
        if not self._url or not self._instance_id or not self._token:
            logger.warning(
                "Tunnel bridge: missing config (url=%s, id=%s, token=%s)",
                "set" if self._url else "MISSING",
                "set" if self._instance_id else "MISSING",
                "set" if self._token else "MISSING",
            )
            return

        logger.info("Tunnel bridge: connecting to %s (instance=%s)", self._url, self._instance_id)

        while not self._closed:
            try:
                await self._connect_once()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Tunnel bridge: connection error: %s", exc)

            if self._closed:
                break
            delay = min(RECONNECT_BASE_S * (2 ** self._reconnect_attempt), RECONNECT_MAX_S)
            self._reconnect_attempt += 1
            logger.info("Tunnel bridge: reconnecting in %.1fs (attempt #%d)", delay, self._reconnect_attempt)
            if self._callbacks.on_reconnecting:
                self._callbacks.on_reconnecting(self._reconnect_attempt)
            await asyncio.sleep(delay)

    async def _connect_once(self) -> None:
        import websockets

        async with websockets.connect(self._url, max_size=2**22) as ws:
            self._ws = ws
            logger.info("Tunnel bridge: WebSocket connected, sending auth...")

            auth_msg = {
                "id": str(uuid.uuid4()),
                "type": "auth",
                "payload": {"instance_id": self._instance_id, "token": self._token},
                "ts": _now_ms(),
            }
            await ws.send(json.dumps(auth_msg))

            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    logger.warning("Tunnel bridge: bad JSON from server")
                    continue

                await self._handle_message(msg)

        self._ws = None
        self._stop_ping()
        if self._callbacks.on_close:
            self._callbacks.on_close()

    async def _handle_message(self, msg: dict[str, Any]) -> None:
        msg_type = msg.get("type", "")

        if msg_type == "auth.ok":
            logger.info("Tunnel bridge: authenticated")
            self._reconnect_attempt = 0
            self._last_pong = time.monotonic()
            self._start_ping()
            if self._callbacks.on_auth_ok:
                self._callbacks.on_auth_ok()

        elif msg_type == "auth.error":
            reason = msg.get("payload", {}).get("reason", "unknown")
            logger.error("Tunnel bridge: auth failed: %s", reason)
            self._closed = True
            if self._callbacks.on_auth_error:
                self._callbacks.on_auth_error(reason)
            if self._ws:
                await self._ws.close()

        elif msg_type == "ping":
            await self._send({"type": "pong", "payload": {}})
            self._last_pong = time.monotonic()

        elif msg_type == "chat.request":
            asyncio.create_task(self._dispatch_chat_request(msg))

        elif msg_type == "chat.cancel":
            logger.debug("Tunnel bridge: chat cancel for %s", msg.get("payload", {}).get("id"))

        elif msg_type == "learning.task":
            asyncio.create_task(self._dispatch_learning_task(msg))

        elif msg_type == "approval.decision":
            asyncio.create_task(self._dispatch_approval_decision(msg))

        else:
            logger.debug("Tunnel bridge: unhandled message type=%s", msg_type)

    async def _dispatch_chat_request(self, msg: dict[str, Any]) -> None:
        if not self.on_chat_request:
            logger.warning("Tunnel bridge: no chat_request handler, ignoring")
            await self.send_response_done(msg.get("id", ""), msg.get("traceId", ""))
            return

        payload = msg.get("payload", {})
        request_id = msg.get("id", "")
        trace_id = msg.get("traceId", "")
        messages = payload.get("messages", [])
        workspace_id = payload.get("workspace_id", "")
        no_reply = payload.get("no_reply", False)
        # 平台侧会话 id：让同一 workspace 的不同对话落到各自的 QwenPaw 队列。
        session_key = str(payload.get("session_id") or "")
        # 本轮的工具审批档位（ToolExecutionLevel），空串表示沿用 agent.json 的默认。
        approval_level = str(payload.get("approval_level") or "")

        try:
            await self.on_chat_request(
                request_id, trace_id, messages, workspace_id, no_reply, session_key,
                approval_level,
            )
        except Exception as exc:
            logger.error("Tunnel bridge: chat_request handler error: %s", exc)
            await self.send_response_error(request_id, trace_id, str(exc))

    async def _dispatch_learning_task(self, msg: dict[str, Any]) -> None:
        if not self.on_learning_task:
            logger.warning("Tunnel bridge: no learning_task handler, ignoring")
            return
        payload = msg.get("payload", {})
        if not isinstance(payload, dict):
            logger.warning("Tunnel bridge: invalid learning_task payload")
            return
        try:
            await self.on_learning_task(payload)
        except Exception as exc:
            logger.error("Tunnel bridge: learning_task handler error: %s", exc)

    async def _dispatch_approval_decision(self, msg: dict[str, Any]) -> None:
        if not self.on_approval_decision:
            logger.warning("Tunnel bridge: no approval_decision handler, ignoring")
            return
        payload = msg.get("payload", {})
        if not isinstance(payload, dict):
            logger.warning("Tunnel bridge: invalid approval_decision payload")
            return
        try:
            await self.on_approval_decision(payload)
        except Exception as exc:
            logger.error("Tunnel bridge: approval_decision handler error: %s", exc)

    async def send_response_chunk(self, reply_to: str, trace_id: str, content: str) -> None:
        await self._send({
            "type": "chat.response.chunk",
            "replyTo": reply_to,
            "traceId": trace_id,
            "payload": {"content": content},
        })

    async def send_response_thinking(self, reply_to: str, trace_id: str, content: str) -> None:
        await self._send({
            "type": "chat.response.thinking",
            "replyTo": reply_to,
            "traceId": trace_id,
            "payload": {"content": content},
        })

    async def send_response_done(self, reply_to: str, trace_id: str) -> None:
        await self._send({
            "type": "chat.response.done",
            "replyTo": reply_to,
            "traceId": trace_id,
            "payload": {},
        })

    async def send_response_tool(
        self,
        reply_to: str,
        trace_id: str,
        call_id: str,
        name: str,
        arguments: str,
        kind: str = "",
    ) -> None:
        payload: dict[str, Any] = {
            "call_id": call_id, "name": name, "arguments": arguments,
        }
        # 工具来源（内置 / 技能 / MCP / Shell）。引擎知道工具是怎么注册的，
        # 带上来平台就不用靠工具名猜，工具卡片才能分类正确。
        if kind:
            payload["kind"] = kind
        await self._send({
            "type": "chat.response.tool",
            "replyTo": reply_to,
            "traceId": trace_id,
            "payload": payload,
        })

    async def send_response_tool_delta(
        self,
        reply_to: str,
        trace_id: str,
        *,
        index: int,
        call_id: str = "",
        name: str = "",
        arguments_delta: str = "",
    ) -> None:
        payload: dict[str, Any] = {"index": index}
        if call_id:
            payload["id"] = call_id
        if name:
            payload["name"] = name
        if arguments_delta:
            payload["arguments_delta"] = arguments_delta
        await self._send({
            "type": "chat.response.tool.delta",
            "replyTo": reply_to,
            "traceId": trace_id,
            "payload": payload,
        })

    async def send_response_tool_result(
        self,
        reply_to: str,
        trace_id: str,
        *,
        call_id: str,
        ok: bool = True,
        result: str = "",
        error: str = "",
        latency_ms: int = 0,
        kb_hits: list[dict[str, Any]] | None = None,
    ) -> None:
        payload: dict[str, Any] = {"call_id": call_id, "ok": ok, "latency_ms": latency_ms}
        if result:
            payload["result"] = result
        if error:
            payload["error"] = error
        # 知识库检索命中：后端据此在对话结尾渲染引用来源文件列表。
        if kb_hits:
            payload["kb_hits"] = kb_hits
        await self._send({
            "type": "chat.response.tool.result",
            "replyTo": reply_to,
            "traceId": trace_id,
            "payload": payload,
        })

    async def send_response_approval(
        self,
        reply_to: str,
        trace_id: str,
        payload: dict[str, Any],
    ) -> None:
        """工具审批帧：无 status 表示新的待审批请求，有 status 表示审批已有结论。"""
        await self._send({
            "type": "chat.response.approval",
            "replyTo": reply_to,
            "traceId": trace_id,
            "payload": payload,
        })

    async def send_response_error(self, reply_to: str, trace_id: str, error: str) -> None:
        await self._send({
            "type": "chat.response.error",
            "replyTo": reply_to,
            "traceId": trace_id,
            "payload": {"error": error},
        })

    async def list_peers(self, workspace_id: str) -> list[dict]:
        import httpx

        if not self._api_url or not workspace_id or not self._instance_id:
            return []
        url = f"{self._api_url}/workspaces/{workspace_id}/topology/reachable?instance_id={self._instance_id}"
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(
                    url,
                    headers={"Authorization": f"Bearer {self._token}"},
                )
            if resp.status_code != 200:
                return []
            data = resp.json()
            return data.get("data", {}).get("reachable", [])
        except Exception:
            return []

    async def _send(self, msg: dict[str, Any]) -> None:
        if not self._ws:
            return
        msg.setdefault("id", str(uuid.uuid4()))
        msg.setdefault("ts", _now_ms())
        try:
            await self._ws.send(json.dumps(msg))
        except Exception as exc:
            logger.warning("Tunnel bridge: send failed: %s", exc)

    def _start_ping(self) -> None:
        self._stop_ping()
        self._ping_task = asyncio.create_task(self._ping_loop())

    def _stop_ping(self) -> None:
        if self._ping_task:
            self._ping_task.cancel()
            self._ping_task = None

    async def _ping_loop(self) -> None:
        try:
            while self._ws and not self._closed:
                await asyncio.sleep(PING_CHECK_INTERVAL_S)
                if time.monotonic() - self._last_pong > PONG_TIMEOUT_S:
                    logger.warning("Tunnel bridge: pong timeout, reconnecting")
                    await self._ws.close()
                    break
        except asyncio.CancelledError:
            return

    async def close(self) -> None:
        self._closed = True
        self._stop_ping()
        if self._ws:
            await self._ws.close()


def _now_ms() -> int:
    return int(time.time() * 1000)
