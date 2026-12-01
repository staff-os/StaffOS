"""End-to-end tests for the typed AgentEvent SSE stream on /chat."""

import json

import pytest


def _parse_sse(text: str) -> list[dict]:
    out = []
    for block in text.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                out.append(json.loads(line[len("data: "):]))
    return out


@pytest.mark.asyncio
async def test_chat_emits_typed_events(
    portal_client, workbench_session_fixture, mock_tunnel_chat_stream,
):
    """A successful chat returns SSE with typed agent events."""
    mock_tunnel_chat_stream([
        {"content": "Hello "},
        {"content": "world."},
    ])
    resp = await portal_client.post(
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
        json={"message": "hi"},
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)

    types = [e["type"] for e in events]
    assert types[0] == "run.started"
    assert "message.delta" in types
    assert types[-1] == "run.completed"

    text = "".join(e["delta"] for e in events if e["type"] == "message.delta")
    assert text == "Hello world."


@pytest.mark.asyncio
async def test_chat_emits_run_error_on_tunnel_failure(
    portal_client, workbench_session_fixture, mock_tunnel_chat_stream,
):
    mock_tunnel_chat_stream(raise_=ConnectionError("tunnel down"))
    resp = await portal_client.post(
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
        json={"message": "hi"},
    )
    events = _parse_sse(resp.text)
    assert events[-1]["type"] == "run.error"
    assert "tunnel down" in events[-1]["error"]
