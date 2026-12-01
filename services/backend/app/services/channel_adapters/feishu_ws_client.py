"""Feishu WebSocket long-connection client using lark-oapi SDK.

Receives im.message.receive_v1 events and routes them into the workspace,
reusing the same message handling logic as the HTTP webhook endpoint.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import TYPE_CHECKING

import lark_oapi as lark
from lark_oapi.api.im.v1.model.p2_im_message_receive_v1 import P2ImMessageReceiveV1
from lark_oapi.event.dispatcher_handler import EventDispatcherHandler
from lark_oapi.ws import Client as LarkWSClient

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


async def _handle_message_event(
    chat_id: str,
    sender_open_id: str,
    content: str,
) -> None:
    """Core message routing — shared between webhook and ws modes.

    This function is currently a no-op stub until channel routing is reimplemented.
    """
    if not content:
        return

    logger.warning(
        "Feishu message routing is disabled: "
        "chat_id=%s open_id=%s content_len=%d",
        chat_id, sender_open_id, len(content),
    )


def _extract_text_content(message: dict) -> str:
    msg_type = message.get("message_type", "")
    if msg_type == "text":
        try:
            return json.loads(message.get("content", "{}")).get("text", "")
        except Exception:
            return message.get("content", "")
    return f"[{msg_type} message]"


class FeishuWSClient:
    """Manages a single Feishu WebSocket long-connection for one app."""

    def __init__(self, app_id: str, app_secret: str, encrypt_key: str = "", verification_token: str = ""):
        self._app_id = app_id
        self._app_secret = app_secret
        self._thread: threading.Thread | None = None
        self._client: LarkWSClient | None = None

        handler = (
            EventDispatcherHandler.builder(encrypt_key, verification_token)
            .register_p2_im_message_receive_v1(self._on_message)
            .build()
        )

        self._client = LarkWSClient(
            app_id=app_id,
            app_secret=app_secret,
            event_handler=handler,
            log_level=lark.LogLevel.WARNING,
        )

    def _on_message(self, event: P2ImMessageReceiveV1) -> None:
        """Called by lark-oapi when im.message.receive_v1 arrives."""
        import asyncio

        msg = event.event.message
        sender = event.event.sender

        chat_id = msg.chat_id if msg else ""
        sender_open_id = sender.sender_id.open_id if sender and sender.sender_id else ""

        message_dict = {}
        if msg:
            message_dict = {
                "message_type": msg.message_type or "",
                "content": msg.content or "",
            }
        content = _extract_text_content(message_dict)

        try:
            loop = asyncio.new_event_loop()
            loop.run_until_complete(
                _handle_message_event(chat_id, sender_open_id, content)
            )
            loop.close()
        except Exception as e:
            logger.error("Feishu WS message handling error: %s", e)

    def start(self) -> None:
        """Start the WebSocket connection in a background daemon thread."""
        if self._thread and self._thread.is_alive():
            logger.warning("Feishu WS client already running for app_id=%s", self._app_id)
            return

        def _run() -> None:
            try:
                logger.info("Starting Feishu WS long-connection: app_id=%s", self._app_id)
                self._client.start()
            except Exception as e:
                logger.error("Feishu WS client crashed: app_id=%s err=%s", self._app_id, e)

        self._thread = threading.Thread(target=_run, daemon=True, name=f"feishu-ws-{self._app_id[:8]}")
        self._thread.start()

    def stop(self) -> None:
        """Best-effort shutdown. The daemon thread will terminate with the process."""
        logger.info("Stopping Feishu WS client: app_id=%s", self._app_id)
