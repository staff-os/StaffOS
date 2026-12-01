"""Tunnel message protocol — type-safe definitions for WebSocket tunnel messages."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class TunnelMessageType(str, Enum):
    # Backend -> Instance
    AUTH_OK = "auth.ok"
    AUTH_ERROR = "auth.error"
    CHAT_REQUEST = "chat.request"
    CHAT_CANCEL = "chat.cancel"
    LEARNING_TASK = "learning.task"
    PING = "ping"
    CONFIG_PUSH = "config.push"
    # 工具审批结论（qwenpaw 引擎）：不走对话消息，避免与被阻塞的请求争同一条
    # 优先级队列而死锁，由 channel 插件直接 resolve 引擎侧的等待。
    APPROVAL_DECISION = "approval.decision"

    # Instance -> Backend
    AUTH = "auth"
    CHAT_RESPONSE_CHUNK = "chat.response.chunk"
    CHAT_RESPONSE_DONE = "chat.response.done"
    CHAT_RESPONSE_ERROR = "chat.response.error"
    CHAT_RESPONSE_TOOL = "chat.response.tool"
    CHAT_RESPONSE_TOOL_DELTA = "chat.response.tool.delta"
    CHAT_RESPONSE_TOOL_RESULT = "chat.response.tool.result"
    CHAT_RESPONSE_THINKING = "chat.response.thinking"
    # 工具审批：无 status 表示新的待审批请求，有 status 表示审批已有结论。
    CHAT_RESPONSE_APPROVAL = "chat.response.approval"
    # Direct agent-event passthrough: the channel plugin subscribes to OpenClaw's
    # in-process agent-event bus and forwards tool/thinking/plan events verbatim,
    # bypassing the lossy chat-completions SSE translation. payload = {stream, data, seq}.
    CHAT_RESPONSE_AGENT_EVENT = "chat.response.agent_event"
    # 「这一轮还活着，只是当前这步很久不出声」。带 reply_to，被 AsyncChatStream 就地
    # 吞掉——只用来把静默计时清零，不产出任何事件、不进消费循环。
    #
    # 没有它的话，一次长工具调用（评测、批量分析）会在 CHAT_STREAM_IDLE_TIMEOUT_S
    # 上撞死：平台分不清「引擎在忙」和「引擎死了」，放弃流之后孤儿处置还会补一刀
    # chat.cancel 把干了半小时活的 CLI 杀掉。见 docs/后台任务运行可见与自动汇报.md。
    CHAT_RESPONSE_KEEPALIVE = "chat.response.keepalive"
    # 实例主动报备一轮「引擎自发的对话」：DataAgent 的后台任务跑完后会自己开一轮做
    # 汇报，那一轮不对应任何 chat.request，所以这一帧**没有 reply_to**。payload 里的
    # push_id 由 bridge 现造，平台据此建 run 并注册路由，本轮后续的 chat.response.*
    # 都照常带 replyTo=push_id 回来。见 services/pushed_run_service.py。
    CHAT_PUSH_BEGIN = "chat.push.begin"
    COLLABORATION_MESSAGE = "collaboration.message"
    PONG = "pong"
    STATUS_REPORT = "status.report"


@dataclass
class TunnelMessage:
    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    reply_to: str = ""
    trace_id: str = ""
    ts: int = field(default_factory=lambda: int(time.time() * 1000))

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "type": self.type,
            "payload": self.payload,
            "ts": self.ts,
        }
        if self.reply_to:
            d["replyTo"] = self.reply_to
        if self.trace_id:
            d["traceId"] = self.trace_id
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TunnelMessage:
        return cls(
            id=d.get("id", str(uuid.uuid4())),
            type=d.get("type", ""),
            payload=d.get("payload", {}),
            reply_to=d.get("replyTo", ""),
            trace_id=d.get("traceId", ""),
            ts=d.get("ts", int(time.time() * 1000)),
        )
