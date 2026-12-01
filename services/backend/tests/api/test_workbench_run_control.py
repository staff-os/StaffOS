"""Tests for workbench run control: abort / pause / resume via registry."""
import asyncio
from unittest.mock import patch

import pytest
from httpx import AsyncClient

from app.services.agent_run_registry import agent_run_registry


@pytest.mark.asyncio
async def test_abort_signal_before_first_chunk_emits_run_aborted(
    portal_client: AsyncClient, workbench_session_fixture,
):
    """Asserts the cancel-check at the top of the stream loop emits run.aborted.

    httpx ASGITransport buffers SSE so true concurrent abort isn't observable
    in-process. We instead flip cancel synchronously at run registration so the
    first iteration of the loop sees the flag set and aborts immediately.
    """
    real_register = agent_run_registry.register

    def spy_register(run_id: str):
        ev = real_register(run_id)
        # Immediately flip the cancel flag so the first iteration aborts.
        agent_run_registry.signal_cancel(run_id)
        return ev

    async def slow_tunnel_stream():
        from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType
        yield TunnelMessage(type=TunnelMessageType.CHAT_RESPONSE_CHUNK,
                            payload={"content": "hello"})
        # Should never reach here — stream aborts first.
        await asyncio.sleep(5)

    async def fake_send_chat_request(*args, **kwargs):
        return slow_tunnel_stream()

    from app.services.tunnel import tunnel_adapter

    with patch.object(agent_run_registry, "register", side_effect=spy_register), \
         patch.object(tunnel_adapter, "send_chat_request",
                      side_effect=fake_send_chat_request), \
         patch.object(type(tunnel_adapter), "connected_instances",
                      property(lambda self: {workbench_session_fixture.instance_id})):

        resp = await portal_client.post(
            f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
            json={"message": "go"},
        )

    assert resp.status_code == 200
    assert "\"run.aborted\"" in resp.text


@pytest.mark.asyncio
async def test_pause_resume_endpoints_flip_event(
    portal_client: AsyncClient, workbench_session_fixture,
):
    """POST /runs/{id}/pause and /resume toggle the registry pause_event."""
    # Pre-register a run id so endpoints have something to act on.
    import uuid
    run_id = f"test-run-pause-resume-{uuid.uuid4().hex[:8]}"
    agent_run_registry.register(run_id)
    try:
        # Also persist a minimal AgentRun row so _load_run_for_user finds it.
        from app.core.deps import async_session_factory
        from app.models.agent_run import AgentRun
        async with async_session_factory() as db:
            db.add(AgentRun(
                id=run_id, session_id=workbench_session_fixture.id,
                user_id=workbench_session_fixture.user_id,
                instance_id=workbench_session_fixture.instance_id,
                goal="t", model="m", status="running",
            ))
            await db.commit()

        ev = agent_run_registry.pause_event(run_id)
        assert ev is not None and not ev.is_set()

        r = await portal_client.post(
            f"/api/v1/workbench/runs/{run_id}/pause",
        )
        assert r.status_code == 200, r.text
        assert agent_run_registry.pause_event(run_id).is_set()

        r = await portal_client.post(
            f"/api/v1/workbench/runs/{run_id}/resume",
        )
        assert r.status_code == 200, r.text
        assert not agent_run_registry.pause_event(run_id).is_set()
    finally:
        agent_run_registry.unregister(run_id)


@pytest.mark.asyncio
async def test_stream_loop_honors_cancel_between_chunks(
    db_session, workbench_session_fixture,
):
    """Whitebox test: cancel set mid-iteration emits run.aborted at the next boundary."""
    from app.services.agent_event_emitter import AgentEventEmitter
    from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType

    emitter = AgentEventEmitter(
        db=db_session,
        session_id=workbench_session_fixture.id,
        user_id=workbench_session_fixture.user_id,
        instance_id=workbench_session_fixture.instance_id,
        model="m", goal="g",
    )
    await emitter.start()
    cancel_event = agent_run_registry.cancel_event(emitter.run_id)
    assert cancel_event is not None

    chunks = [
        TunnelMessage(type=TunnelMessageType.CHAT_RESPONSE_CHUNK, payload={"content": "a"}),
        TunnelMessage(type=TunnelMessageType.CHAT_RESPONSE_CHUNK, payload={"content": "b"}),
    ]

    yielded: list[str] = []

    async def fake_stream():
        for c in chunks:
            yield c
            cancel_event.set()  # set after first chunk so 2nd iter sees it

    seen_first_chunk = False
    async for chunk_msg in fake_stream():
        if cancel_event.is_set():
            yielded.append(await emitter.run_aborted())
            break
        if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_CHUNK:
            yielded.append(await emitter.message_delta(chunk_msg.payload["content"]))
            seen_first_chunk = True

    assert seen_first_chunk
    assert any('"run.aborted"' in s for s in yielded)


@pytest.mark.asyncio
async def test_abort_run_forwards_chat_cancel_to_instance(
    portal_client: AsyncClient, workbench_session_fixture,
):
    """POST /runs/{id}/abort forwards a CHAT_CANCEL over the tunnel.

    This is what actually stops the upstream OpenClaw agent (not just the local
    SSE forwarding): the binding set when the chat request was dispatched lets
    abort_run target the exact in-flight request.
    """
    import uuid
    from unittest.mock import AsyncMock

    from app.core.deps import async_session_factory
    from app.models.agent_run import AgentRun
    from app.services.tunnel import tunnel_adapter

    run_id = f"test-run-cancel-{uuid.uuid4().hex[:8]}"
    request_id = f"req-{uuid.uuid4().hex[:8]}"
    agent_run_registry.register(run_id)
    agent_run_registry.bind_request(
        run_id, workbench_session_fixture.instance_id, request_id,
    )
    try:
        async with async_session_factory() as db:
            db.add(AgentRun(
                id=run_id, session_id=workbench_session_fixture.id,
                user_id=workbench_session_fixture.user_id,
                instance_id=workbench_session_fixture.instance_id,
                goal="t", model="m", status="running",
            ))
            await db.commit()

        with patch.object(
            tunnel_adapter, "send_chat_cancel", new=AsyncMock(return_value=True),
        ) as mock_cancel:
            r = await portal_client.post(f"/api/v1/workbench/runs/{run_id}/abort")
        assert r.status_code == 200, r.text
        # cancel flag set locally...
        assert agent_run_registry.cancel_event(run_id).is_set()
        # ...and CHAT_CANCEL forwarded to the bound instance + request.
        mock_cancel.assert_awaited_once_with(
            workbench_session_fixture.instance_id, request_id,
        )
    finally:
        agent_run_registry.unregister(run_id)


@pytest.mark.asyncio
async def test_aborted_run_persists_partial_reply(
    portal_client: AsyncClient, workbench_session_fixture,
):
    """A run cancelled mid-stream keeps the partial reply it already produced.

    Cancel is flipped after the first chunk is consumed, so the next loop
    iteration aborts with a non-empty accumulated response — which must be
    persisted as an agent message (so the next turn can continue from it).
    """
    captured: dict[str, object] = {}
    real_register = agent_run_registry.register

    def spy_register(run_id: str):
        ev = real_register(run_id)
        captured["run_id"] = run_id
        captured["cancel"] = ev
        return ev

    async def stream_then_cancel():
        from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType
        yield TunnelMessage(type=TunnelMessageType.CHAT_RESPONSE_CHUNK,
                            payload={"content": "partial answer"})
        # First chunk consumed; flip cancel so the next iteration aborts.
        captured["cancel"].set()  # type: ignore[union-attr]
        yield TunnelMessage(type=TunnelMessageType.CHAT_RESPONSE_CHUNK,
                            payload={"content": " dropped"})

    async def fake_send_chat_request(*args, **kwargs):
        return stream_then_cancel()

    from app.services.tunnel import tunnel_adapter

    with patch.object(agent_run_registry, "register", side_effect=spy_register), \
         patch.object(tunnel_adapter, "send_chat_request",
                      side_effect=fake_send_chat_request), \
         patch.object(type(tunnel_adapter), "connected_instances",
                      property(lambda self: {workbench_session_fixture.instance_id})):
        resp = await portal_client.post(
            f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
            json={"message": "go"},
        )

    assert resp.status_code == 200
    assert '"run.aborted"' in resp.text

    run_id = captured["run_id"]
    from sqlalchemy import select

    from app.core.deps import async_session_factory
    from app.models.workspace_message import WorkspaceMessage

    async with async_session_factory() as db:
        rows = (await db.execute(
            select(WorkspaceMessage).where(
                WorkspaceMessage.run_id == run_id,
                WorkspaceMessage.sender_type == "agent",
            )
        )).scalars().all()
    assert any("partial answer" in (m.content or "") for m in rows), \
        "aborted run must persist the partial reply produced before cancel"
