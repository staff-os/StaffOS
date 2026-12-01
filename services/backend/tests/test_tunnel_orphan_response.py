"""没人接的 chat 响应帧（孤儿流）该怎么收场。

backend 重启会把 TunnelAdapter._instance_streams 连同驱动这一轮的 SSE 协程一起
带走，实例却毫不知情地继续推帧。2026-09-09 线上那次，378 帧全被静默丢弃、逐帧
刷了 378 条 warning，而实例停在工具审批上干等 240s 超时按拒绝——用户看到的是一
张永远等不到结论的审批卡。

这里锁住修复后的行为：孤儿流只报一次，并且立刻回一帧 chat.cancel 让引擎收手。
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.services.tunnel.adapter import (
    ORPHAN_MEMO_MAX,
    AsyncChatStream,
    TunnelAdapter,
    _InstanceConnection,
)
from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType

INSTANCE_ID = "inst-orphan-001"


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
async def test_orphan_frame_cancels_the_run():
    """没人接的过程帧 —— 立刻叫停实例那一轮，别让它跑给虚空看。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)
    adapter.send_chat_cancel = AsyncMock(return_value=True)

    await adapter._on_chat_response(
        conn, _frame(TunnelMessageType.CHAT_RESPONSE_APPROVAL),
    )

    adapter.send_chat_cancel.assert_awaited_once_with(INSTANCE_ID, "req-1")


@pytest.mark.asyncio
async def test_orphan_cancel_sent_only_once_per_request():
    """一轮作废后还会有几百帧陆续到达，cancel 和告警都只该发一次。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)
    adapter.send_chat_cancel = AsyncMock(return_value=True)

    for _ in range(50):
        await adapter._on_chat_response(
            conn, _frame(TunnelMessageType.CHAT_RESPONSE_THINKING),
        )

    assert adapter.send_chat_cancel.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("msg_type", [
    TunnelMessageType.CHAT_RESPONSE_DONE,
    TunnelMessageType.CHAT_RESPONSE_ERROR,
])
async def test_orphan_terminal_frame_does_not_cancel(msg_type: str):
    """收尾帧说明引擎自己已经结束了这一轮，再送取消没有意义。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)
    adapter.send_chat_cancel = AsyncMock(return_value=True)

    await adapter._on_chat_response(conn, _frame(msg_type))

    adapter.send_chat_cancel.assert_not_awaited()


@pytest.mark.asyncio
async def test_routable_frame_never_cancels():
    """流还注册着就是正常投递，一帧都不该往 cancel 那条路上走。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)
    queue = conn.register_stream("req-1")
    adapter.send_chat_cancel = AsyncMock(return_value=True)

    await adapter._on_chat_response(
        conn, _frame(TunnelMessageType.CHAT_RESPONSE_CHUNK),
    )

    adapter.send_chat_cancel.assert_not_awaited()
    assert queue.qsize() == 1


@pytest.mark.asyncio
async def test_orphan_memo_is_bounded():
    """去重表不能无限涨：超出窗口就淘汰最老的那条。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)
    adapter.send_chat_cancel = AsyncMock(return_value=True)

    for i in range(ORPHAN_MEMO_MAX + 10):
        await adapter._on_chat_response(
            conn, _frame(TunnelMessageType.CHAT_RESPONSE_THINKING, f"req-{i}"),
        )

    assert len(adapter._orphan_requests) == ORPHAN_MEMO_MAX
    assert "req-0" not in adapter._orphan_requests
    assert f"req-{ORPHAN_MEMO_MAX + 9}" in adapter._orphan_requests


@pytest.mark.asyncio
async def test_cancel_failure_does_not_break_the_message_loop():
    """cancel 送不下去也只能认了，剩下的帧照样要读。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)
    adapter.send_chat_cancel = AsyncMock(side_effect=RuntimeError("socket gone"))

    await adapter._on_chat_response(
        conn, _frame(TunnelMessageType.CHAT_RESPONSE_APPROVAL),
    )


@pytest.mark.asyncio
async def test_aclose_unregisters_so_later_frames_are_orphans():
    """消费方走了要能撤掉注册，否则后续帧永远是「有人接」的假象。

    2026-09-10 线上那条：浏览器断开后消费循环没了，流却还挂在
    ``_instance_streams`` 里 —— 引擎每一帧都被投进一个没人读的队列，既不判孤儿
    也不下发 chat.cancel，一条告警都没有，整轮就这么静默丢掉了。
    """
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)
    adapter.send_chat_cancel = AsyncMock(return_value=True)

    stream = AsyncChatStream(conn, "req-1", trace_id="")
    # 注册还在的时候，帧被路由进队列，不算孤儿。
    await adapter._on_chat_response(
        conn, _frame(TunnelMessageType.CHAT_RESPONSE_APPROVAL),
    )
    adapter.send_chat_cancel.assert_not_awaited()

    await stream.aclose()

    await adapter._on_chat_response(
        conn, _frame(TunnelMessageType.CHAT_RESPONSE_APPROVAL),
    )
    adapter.send_chat_cancel.assert_awaited_once_with(INSTANCE_ID, "req-1")


@pytest.mark.asyncio
async def test_aclose_is_idempotent():
    """正常收尾的流已经自己注销过，收尾路径上再关一次不该炸。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)

    stream = AsyncChatStream(conn, "req-2", trace_id="")
    await stream.aclose()
    await stream.aclose()
