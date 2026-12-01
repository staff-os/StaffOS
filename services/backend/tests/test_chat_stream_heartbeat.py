"""AsyncChatStream 静默心跳测试。

工具审批会让引擎阻塞数分钟且期间隧道上一帧不发，而 portal 网关 /api/ 的
proxy_read_timeout 是 300s。没有心跳时到浏览器的 SSE 会先被掐断，run 被判为
aborted，待处理的审批卡片也就再也点不动了。
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.tunnel.adapter import (
    STREAM_HEARTBEAT,
    AsyncChatStream,
    _InstanceConnection,
)
from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType

INSTANCE_ID = "inst-heartbeat-001"


def _make_conn() -> _InstanceConnection:
    from starlette.websockets import WebSocketState

    ws: MagicMock = AsyncMock()
    ws.client_state = WebSocketState.CONNECTED
    return _InstanceConnection(ws, INSTANCE_ID, {})


def _make_stream(**kw) -> AsyncChatStream:
    return AsyncChatStream(
        _make_conn(), "req-1", "trace-1",
        heartbeat_interval=kw.get("heartbeat_interval", 0.01),
        idle_timeout=kw.get("idle_timeout", 10.0),
    )


@pytest.mark.asyncio
async def test_heartbeat_off_by_default_keeps_single_wait_behaviour():
    """群聊/协作/定时任务那几条链路不需要心跳，行为必须保持原样。"""
    stream = AsyncChatStream(
        _make_conn(), "req-1", "trace-1", idle_timeout=0.02,
    )

    with pytest.raises(StopAsyncIteration):
        await stream.__anext__()


@pytest.mark.asyncio
async def test_silence_yields_heartbeat_without_ending_stream():
    stream = _make_stream()

    first = await stream.__anext__()
    second = await stream.__anext__()

    assert first.type == STREAM_HEARTBEAT
    assert second.type == STREAM_HEARTBEAT


@pytest.mark.asyncio
async def test_real_frame_still_delivered_after_heartbeats():
    stream = _make_stream()
    assert (await stream.__anext__()).type == STREAM_HEARTBEAT

    chunk = TunnelMessage(
        type=TunnelMessageType.CHAT_RESPONSE_CHUNK, payload={"content": "hi"},
    )
    stream._queue.put_nowait(chunk)

    assert await stream.__anext__() is chunk


@pytest.mark.asyncio
async def test_idle_budget_resets_on_real_frame():
    """真实帧到达要把静默预算清零，否则一次长审批之后流会提前放弃。"""
    stream = _make_stream(heartbeat_interval=0.01, idle_timeout=0.05)

    for _ in range(4):
        assert (await stream.__anext__()).type == STREAM_HEARTBEAT

    stream._queue.put_nowait(TunnelMessage(
        type=TunnelMessageType.CHAT_RESPONSE_CHUNK, payload={"content": "hi"},
    ))
    assert (await stream.__anext__()).type == TunnelMessageType.CHAT_RESPONSE_CHUNK

    # 预算已清零，又能继续心跳而不是立刻结束。
    assert (await stream.__anext__()).type == STREAM_HEARTBEAT


@pytest.mark.asyncio
async def test_stream_gives_up_after_idle_timeout():
    stream = _make_stream(heartbeat_interval=0.01, idle_timeout=0.03)

    with pytest.raises(StopAsyncIteration):
        for _ in range(20):
            await stream.__anext__()


@pytest.mark.asyncio
async def test_done_frame_ends_stream_and_unregisters():
    stream = _make_stream()
    done = TunnelMessage(type=TunnelMessageType.CHAT_RESPONSE_DONE, payload={})
    stream._queue.put_nowait(done)

    assert await stream.__anext__() is done
    assert "req-1" not in stream._conn._instance_streams
    with pytest.raises(StopAsyncIteration):
        await stream.__anext__()


@pytest.mark.asyncio
async def test_heartbeat_does_not_starve_a_frame_arriving_mid_wait():
    stream = _make_stream(heartbeat_interval=0.05)

    async def deliver_late():
        await asyncio.sleep(0.01)
        stream._queue.put_nowait(TunnelMessage(
            type=TunnelMessageType.CHAT_RESPONSE_CHUNK, payload={"content": "late"},
        ))

    asyncio.create_task(deliver_late())
    msg = await stream.__anext__()
    assert msg.payload["content"] == "late"
