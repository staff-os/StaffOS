"""长工具调用期间的保活帧，以及空闲放弃后的孤儿处置。

2026-09-10 线上：一次 `TaskOutput(block=true, timeout=600000)` 让引擎静默地等后台
评测，隧道上 600s 一帧都没有。平台按 CHAT_STREAM_IDLE_TIMEOUT_S 放弃了这一轮，随
后引擎补发的帧成了孤儿，孤儿处置又下发 chat.cancel，CLI 被 force-kill——干了十分
钟的活当场没了，评测子进程被过继给 init 继续跑但再也没人接收。

修复是两段的，这里把两段都锁住：
1. bridge 在工具执行期间每 60s 发一帧 chat.response.keepalive，AsyncChatStream
   就地吞掉，只清零静默计时，不产出任何事件；
2. 真的等到超时放弃时记一笔，之后到达的帧照样是孤儿，但不再补刀 chat.cancel。
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.services.tunnel.adapter import (
    STREAM_HEARTBEAT,
    AsyncChatStream,
    TunnelAdapter,
    _InstanceConnection,
)
from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType

INSTANCE_ID = "inst-keepalive-001"


def _make_conn(adapter: TunnelAdapter) -> _InstanceConnection:
    ws = AsyncMock()
    from starlette.websockets import WebSocketState
    ws.client_state = WebSocketState.CONNECTED
    streams = adapter._instance_streams.setdefault(INSTANCE_ID, {})
    conn = _InstanceConnection(ws, INSTANCE_ID, streams)
    adapter._connections[INSTANCE_ID] = conn
    return conn


def _frame(msg_type: str, reply_to: str = "req-1") -> TunnelMessage:
    return TunnelMessage(type=msg_type, reply_to=reply_to, payload={})


@pytest.mark.asyncio
async def test_keepalive_is_swallowed_not_yielded():
    """保活帧不该露到消费方：漏认类型的那个会把它当成一帧空正文。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)
    stream = AsyncChatStream(conn, "req-1", "trace-1")

    await adapter._on_chat_response(conn, _frame(TunnelMessageType.CHAT_RESPONSE_KEEPALIVE))
    await adapter._on_chat_response(conn, _frame(TunnelMessageType.CHAT_RESPONSE_CHUNK))
    await adapter._on_chat_response(conn, _frame(TunnelMessageType.CHAT_RESPONSE_DONE))

    types = [msg.type async for msg in stream]
    assert types == [
        TunnelMessageType.CHAT_RESPONSE_CHUNK,
        TunnelMessageType.CHAT_RESPONSE_DONE,
    ]


@pytest.mark.asyncio
async def test_keepalive_resets_the_idle_countdown():
    """保活帧一到，攒了半天的静默计时要归零，这一轮才能继续等下去。"""
    conn = _InstanceConnection(AsyncMock(), INSTANCE_ID, {})
    stream = AsyncChatStream(
        conn, "req-1", "trace-1", heartbeat_interval=0.01, idle_timeout=0.05,
    )

    # 先空转几轮心跳把 _idle_elapsed 攒到接近超时。
    for _ in range(4):
        msg = await stream.__anext__()
        assert msg.type == STREAM_HEARTBEAT
    assert stream._idle_elapsed > 0

    conn._instance_streams["req-1"].put_nowait(
        _frame(TunnelMessageType.CHAT_RESPONSE_KEEPALIVE),
    )
    conn._instance_streams["req-1"].put_nowait(_frame(TunnelMessageType.CHAT_RESPONSE_CHUNK))
    # 保活帧被吞掉，下一次迭代拿到的是那帧内容，且计时已归零。
    msg = await stream.__anext__()
    assert msg.type == TunnelMessageType.CHAT_RESPONSE_CHUNK
    assert stream._idle_elapsed == 0.0


@pytest.mark.asyncio
async def test_idle_giveup_is_recorded():
    """等不及了要留个记号，孤儿处置靠它区分「实例掉队」和「我们自己放弃」。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)
    stream = AsyncChatStream(
        conn, "req-1", "trace-1", idle_timeout=0.01,
        on_idle_giveup=adapter._remember_idle_giveup,
    )

    with pytest.raises(StopAsyncIteration):
        await stream.__anext__()

    assert "req-1" in adapter._idle_giveups
    assert "req-1" not in conn._instance_streams


@pytest.mark.asyncio
async def test_idle_giveup_suppresses_orphan_cancel():
    """空闲放弃的那一轮不下发 chat.cancel——引擎多半正忙着干活。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)
    adapter.send_chat_cancel = AsyncMock(return_value=True)
    adapter._remember_idle_giveup("req-1")

    await adapter._on_chat_response(conn, _frame(TunnelMessageType.CHAT_RESPONSE_CHUNK))

    adapter.send_chat_cancel.assert_not_awaited()


@pytest.mark.asyncio
async def test_other_orphans_still_get_cancelled():
    """只豁免空闲放弃的那一轮，别的孤儿照旧要叫停，否则等于把上一个修复退回去。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)
    adapter.send_chat_cancel = AsyncMock(return_value=True)
    adapter._remember_idle_giveup("req-1")

    await adapter._on_chat_response(
        conn, _frame(TunnelMessageType.CHAT_RESPONSE_CHUNK, "req-2"),
    )

    adapter.send_chat_cancel.assert_awaited_once_with(INSTANCE_ID, "req-2")


@pytest.mark.asyncio
async def test_orphan_keepalive_never_cancels():
    """没人接的保活帧只说明这一轮已经作废了，不该反手去杀引擎。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)
    adapter.send_chat_cancel = AsyncMock(return_value=True)
    adapter._remember_idle_giveup("req-1")

    await adapter._on_chat_response(conn, _frame(TunnelMessageType.CHAT_RESPONSE_KEEPALIVE))

    adapter.send_chat_cancel.assert_not_awaited()
