"""引擎自发轮次（后台任务完成后的自动汇报）的报备与路由。

DataAgent 把长任务丢进后台后就收尾本轮，任务跑完时它会**自己开一轮**做汇报。那一轮
不对应任何 chat.request，过去两侧都整轮丢弃：用户永远等不到结果。修复的做法是 bridge
现造一个 push_id 并先发一帧 ``chat.push.begin``，平台据此建 run 并注册路由。

这里锁住报备那一帧的行为——尤其是**同步注册**：紧随其后的内容帧靠 ``_instance_streams``
路由，晚一步注册就会被判成孤儿、反手一帧 chat.cancel 把引擎掐掉。
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.services.tunnel.adapter import TunnelAdapter, _InstanceConnection
from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType
from app.services.tunnel_stream_consumer import parse_background_tasks

INSTANCE_ID = "inst-push-001"
PUSH_ID = "push-abc"


def _make_conn(adapter: TunnelAdapter) -> _InstanceConnection:
    ws = AsyncMock()
    from starlette.websockets import WebSocketState
    ws.client_state = WebSocketState.CONNECTED
    streams = adapter._instance_streams.setdefault(INSTANCE_ID, {})
    conn = _InstanceConnection(ws, INSTANCE_ID, streams)
    adapter._connections[INSTANCE_ID] = conn
    return conn


def _begin(push_id: str = PUSH_ID, **extra) -> TunnelMessage:
    payload = {"push_id": push_id, "session_key": "sess-1", "workspace_id": "ws-1"}
    payload.update(extra)
    return TunnelMessage(type=TunnelMessageType.CHAT_PUSH_BEGIN, payload=payload)


@pytest.fixture
def captured_pushes(monkeypatch):
    """把消费协程替换掉：这里只验报备与路由，不碰建 run 那一层。"""
    seen: list[tuple] = []

    async def fake_handle(instance_id, push_id, payload, stream):
        seen.append((instance_id, push_id, payload, stream))

    import app.services.pushed_run_service as svc
    monkeypatch.setattr(svc, "handle_pushed_turn", fake_handle)
    return seen


@pytest.mark.asyncio
async def test_push_begin_registers_stream_synchronously(captured_pushes):
    """报备一回来，路由就必须已经建好——不能等到协程被调度。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)

    adapter._on_chat_push_begin(conn, _begin())

    # 注意：这里一次 await 都还没发生。
    assert PUSH_ID in adapter._instance_streams[INSTANCE_ID]
    await asyncio.sleep(0)
    assert [p[1] for p in captured_pushes] == [PUSH_ID]


@pytest.mark.asyncio
async def test_frames_after_push_begin_are_not_orphans(captured_pushes):
    """紧随报备之后的内容帧要落进那条流，而不是被判孤儿叫停引擎。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)
    adapter.send_chat_cancel = AsyncMock(return_value=True)

    adapter._on_chat_push_begin(conn, _begin())
    await adapter._on_chat_response(conn, TunnelMessage(
        type=TunnelMessageType.CHAT_RESPONSE_CHUNK,
        reply_to=PUSH_ID,
        payload={"content": "评测已完成"},
    ))

    adapter.send_chat_cancel.assert_not_awaited()
    queue = adapter._instance_streams[INSTANCE_ID][PUSH_ID]
    assert queue.qsize() == 1


@pytest.mark.asyncio
async def test_push_begin_without_id_is_ignored(captured_pushes):
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)

    adapter._on_chat_push_begin(conn, TunnelMessage(
        type=TunnelMessageType.CHAT_PUSH_BEGIN, payload={"session_key": "sess-1"},
    ))

    await asyncio.sleep(0)
    assert adapter._instance_streams[INSTANCE_ID] == {}
    assert captured_pushes == []


@pytest.mark.asyncio
async def test_duplicate_push_begin_is_ignored(captured_pushes):
    """重复报备不能把第一轮的队列换掉——那会让已经在跑的那轮从此收不到帧。"""
    adapter = TunnelAdapter()
    conn = _make_conn(adapter)

    adapter._on_chat_push_begin(conn, _begin())
    first_queue = adapter._instance_streams[INSTANCE_ID][PUSH_ID]
    adapter._on_chat_push_begin(conn, _begin())

    await asyncio.sleep(0)
    assert adapter._instance_streams[INSTANCE_ID][PUSH_ID] is first_queue
    assert len(captured_pushes) == 1


class TestParseBackgroundTasks:
    """收尾帧里的后台任务快照。前端的「运行中」横幅全靠它。"""

    def test_absent_means_engine_did_not_report(self):
        # None 与 [] 不是一回事：后者是「都跑完了，撤掉横幅」。
        assert parse_background_tasks({}) is None
        assert parse_background_tasks({"background_tasks": []}) == []

    def test_reads_fields(self):
        tasks = parse_background_tasks({"background_tasks": [
            {
                "task_id": "b1",
                "description": "运行安全评测",
                "task_type": "local_bash",
                "started_at": 1757000000000,
            },
        ]})
        assert tasks is not None
        assert tasks[0].task_id == "b1"
        assert tasks[0].description == "运行安全评测"
        assert tasks[0].started_at == 1757000000000

    def test_skips_malformed_entries(self):
        tasks = parse_background_tasks({"background_tasks": [
            "not-a-dict", {"description": "缺 id"}, {"task_id": "ok"},
        ]})
        assert [t.task_id for t in (tasks or [])] == ["ok"]

    def test_non_list_is_treated_as_absent(self):
        assert parse_background_tasks({"background_tasks": "nope"}) is None
