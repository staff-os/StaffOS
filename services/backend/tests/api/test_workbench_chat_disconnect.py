"""浏览器中途断开不该让这一轮报废。

2026-09-10 线上：用户发完消息刷新了一下页面，引擎照跑，平台这边却没人接帧了 ——
回复一个字都没落库，run 永远停在 running，审批请求送不出去被引擎按拒绝处理。
根因是一轮对话原先直接在 SSE 响应生成器里驱动，客户端一断开生成器就被 cancel。

现在这一轮由后台泵驱动（``run_stream_hub``），SSE 只是它的订阅者。
"""

import asyncio
import json

import pytest
from sqlalchemy import select

from app.models.agent_run import AgentRun
from app.models.agent_run_event import AgentRunEvent
from app.models.workbench_session import WorkbenchSession
from app.models.workspace_message import WorkspaceMessage


async def _wait_for_run_finish(db_session, run_id: str, timeout: float = 10.0):
    """等泵把 run 收尾。泵在另一个 task 里跑，只能轮询。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        db_session.expire_all()
        run = (await db_session.execute(
            select(AgentRun).where(AgentRun.id == run_id)
        )).scalar_one_or_none()
        if run is not None and run.status not in ("pending", "running", "planning"):
            return run
        await asyncio.sleep(0.05)
    pytest.fail(f"run {run_id} 在 {timeout}s 内没有收尾")


@pytest.fixture
def slow_tunnel_stream(monkeypatch, test_instance_fixture):
    """一条中途停顿的隧道流：第一段之后歇一会儿再把话说完。

    停顿给测试留出精确断开订阅者的窗口。不用 Event 卡死等测试放行 —— httpx 的
    ASGITransport 关闭响应时会等 app 跑完，那样会两头相互干等。
    """
    def _install(pause_s: float = 0.4):
        from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType

        async def fake_stream():
            yield TunnelMessage(
                type=TunnelMessageType.CHAT_RESPONSE_CHUNK,
                payload={"content": "断开前 "},
            )
            await asyncio.sleep(pause_s)
            yield TunnelMessage(
                type=TunnelMessageType.CHAT_RESPONSE_CHUNK,
                payload={"content": "断开后"},
            )
            yield TunnelMessage(type=TunnelMessageType.CHAT_RESPONSE_DONE, payload={})

        async def fake_send(instance_id, messages, **kw):
            return fake_stream()

        from app.services.tunnel import tunnel_adapter
        monkeypatch.setattr(tunnel_adapter, "send_chat_request", fake_send)
        monkeypatch.setattr(
            type(tunnel_adapter), "connected_instances",
            property(lambda self: {test_instance_fixture.id}),
        )

    return _install


@pytest.mark.asyncio
async def test_client_disconnect_does_not_kill_the_turn(
    portal_client, workbench_session_fixture, db_session, slow_tunnel_stream,
):
    """读到一半就断开 SSE：引擎照常跑完，回复完整落库，run 正常收尾。"""
    slow_tunnel_stream()

    run_id = None
    async with portal_client.stream(
        "POST",
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
        json={"message": "hi"},
    ) as resp:
        assert resp.status_code == 200
        async for line in resp.aiter_lines():
            if not line.startswith("data: "):
                continue
            ev = json.loads(line[len("data: "):])
            if ev["type"] == "run.started":
                run_id = ev["run_id"]
            if ev["type"] == "message.delta":
                break  # 拿到第一段就走人 —— 相当于用户此刻刷新了页面
    assert run_id, "没拿到 run.started"

    run = await _wait_for_run_finish(db_session, run_id)
    assert run.status == "completed", "断开不该让 run 烂在 running 上"

    # 断开之后的帧照样落了库 —— 前端刷新回来 /runs/{id}/events 能补齐。
    events = (await db_session.execute(
        select(AgentRunEvent).where(AgentRunEvent.run_id == run_id)
        .order_by(AgentRunEvent.event_id)
    )).scalars().all()
    deltas = "".join(
        e.payload.get("delta", "") for e in events
        if e.payload.get("type") == "message.delta"
    )
    assert deltas == "断开前 断开后"
    assert events[-1].payload["type"] == "run.completed"

    # 回复整条进了会话历史，不是只有断开前那半句。
    msgs = (await db_session.execute(
        select(WorkspaceMessage).where(WorkspaceMessage.run_id == run_id)
    )).scalars().all()
    assert [m.content for m in msgs] == ["断开前 断开后"]


@pytest.mark.asyncio
async def test_user_message_shows_up_in_session_preview(
    portal_client, workbench_session_fixture, db_session, mock_tunnel_chat_stream,
):
    """agent 一个字都没回时，会话列表也得认得出这条会话已经有话了。

    ``last_message_at`` 同时是列表排序键（见 list_workbench_sessions），只在
    agent 回复时更新的话，一条卡住的会话在侧栏就是「暂无消息」。这里让引擎回
    空正文，preview 只可能来自用户那句。
    """
    mock_tunnel_chat_stream([])  # 只有一帧 done，没有任何正文
    session_id = workbench_session_fixture.id

    resp = await portal_client.post(
        f"/api/v1/workbench/sessions/{session_id}/chat",
        json={"message": "帮我评测一下模型"},
    )
    assert resp.status_code == 200

    # 会话是端点那边改的，本地这份缓存要作废掉重读。id 先取出来：expire 之后
    # 再读属性会走同步 refresh，异步下就是 MissingGreenlet。
    db_session.expire_all()
    s = (await db_session.execute(
        select(WorkbenchSession).where(WorkbenchSession.id == session_id)
    )).scalar_one()
    assert s.last_message_at is not None
    assert s.last_message_preview == "帮我评测一下模型"
