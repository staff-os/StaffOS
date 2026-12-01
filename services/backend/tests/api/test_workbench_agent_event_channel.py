"""Tests for the direct agent-event tunnel channel (CHAT_RESPONSE_AGENT_EVENT).

The channel plugin forwards OpenClaw's in-process tool/thinking/plan events
verbatim; the /chat stream maps them onto typed AgentEvents. These tests cover
that mapping without the lossy chat-completions translation.
"""

import json

import pytest

from app.services.tunnel.protocol import TunnelMessageType


def _parse_sse(text: str) -> list[dict]:
    out = []
    for block in text.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                out.append(json.loads(line[len("data: "):]))
    return out


def _agent_event(stream: str, data: dict):
    return (TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT, {"stream": stream, "data": data})


@pytest.mark.asyncio
async def test_tool_lifecycle_maps_to_invoked_and_completed(
    portal_client, workbench_session_fixture, mock_tunnel_chat_messages,
):
    mock_tunnel_chat_messages([
        _agent_event("tool", {
            "phase": "start", "toolCallId": "c1", "name": "sql.query",
            "args": {"q": "SELECT 1"},
        }),
        _agent_event("tool", {
            "phase": "result", "toolCallId": "c1", "isError": False,
            "result": {"rows": 1},
        }),
        (TunnelMessageType.CHAT_RESPONSE_CHUNK, {"content": "done"}),
    ])
    resp = await portal_client.post(
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
        json={"message": "hi"},
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    by_type = {e["type"]: e for e in events}

    assert "tool.invoked" in by_type
    inv = by_type["tool.invoked"]
    assert inv["call_id"] == "c1"
    assert inv["name"] == "sql.query"
    assert inv["args"] == {"q": "SELECT 1"}

    assert "tool.completed" in by_type
    comp = by_type["tool.completed"]
    assert comp["call_id"] == "c1"
    assert comp["ok"] is True
    assert comp["result"] == {"rows": 1}


@pytest.mark.asyncio
async def test_tool_error_result_marks_not_ok(
    portal_client, workbench_session_fixture, mock_tunnel_chat_messages,
):
    mock_tunnel_chat_messages([
        _agent_event("tool", {"phase": "start", "toolCallId": "c9", "name": "bash"}),
        _agent_event("tool", {
            "phase": "result", "toolCallId": "c9", "isError": True,
            "error": "boom",
        }),
    ])
    resp = await portal_client.post(
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
        json={"message": "hi"},
    )
    events = _parse_sse(resp.text)
    comp = next(e for e in events if e["type"] == "tool.completed")
    assert comp["ok"] is False
    assert comp["error"] == "boom"


@pytest.mark.asyncio
async def test_thinking_stream_maps_to_thinking_delta(
    portal_client, workbench_session_fixture, mock_tunnel_chat_messages,
):
    mock_tunnel_chat_messages([
        _agent_event("thinking", {"delta": "let me "}),
        _agent_event("thinking", {"text": "think"}),
    ])
    resp = await portal_client.post(
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
        json={"message": "hi"},
    )
    events = _parse_sse(resp.text)
    deltas = [e["delta"] for e in events if e["type"] == "thinking.delta"]
    assert deltas == ["let me ", "think"]


@pytest.mark.asyncio
async def test_plan_stream_maps_created_then_updated(
    portal_client, workbench_session_fixture, mock_tunnel_chat_messages,
):
    mock_tunnel_chat_messages([
        _agent_event("plan", {"steps": ["read", "write"]}),
        _agent_event("plan", {"steps": [{"title": "read"}, {"title": "write"}, {"title": "ship"}]}),
    ])
    resp = await portal_client.post(
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
        json={"message": "hi"},
    )
    events = _parse_sse(resp.text)
    types = [e["type"] for e in events]
    assert "plan.created" in types
    assert "plan.updated" in types
    created = next(e for e in events if e["type"] == "plan.created")
    assert [s["title"] for s in created["steps"]] == ["read", "write"]
    updated = next(e for e in events if e["type"] == "plan.updated")
    assert [s["title"] for s in updated["steps"]] == ["read", "write", "ship"]


@pytest.mark.asyncio
async def test_tool_source_mapping(
    portal_client, workbench_session_fixture, mock_tunnel_chat_messages,
):
    mock_tunnel_chat_messages([
        _agent_event("tool", {"phase": "start", "toolCallId": "m1", "name": "mcp__github__create_issue"}),
        _agent_event("tool", {"phase": "start", "toolCallId": "b1", "name": "read_file"}),
    ])
    resp = await portal_client.post(
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
        json={"message": "hi"},
    )
    events = _parse_sse(resp.text)
    invoked = {e["call_id"]: e for e in events if e["type"] == "tool.invoked"}
    assert invoked["m1"]["source"] == "mcp"
    assert invoked["b1"]["source"] == "builtin"


@pytest.mark.asyncio
async def test_malformed_agent_event_does_not_crash_stream(
    portal_client, workbench_session_fixture, mock_tunnel_chat_messages,
):
    mock_tunnel_chat_messages([
        _agent_event("tool", {"phase": "start"}),                 # missing toolCallId
        _agent_event("tool", {"phase": "result", "toolCallId": "x"}),  # result w/o start
        _agent_event("plan", {"steps": []}),                       # empty plan
        _agent_event("unknown", {"foo": "bar"}),                   # unknown stream
        (TunnelMessageType.CHAT_RESPONSE_CHUNK, {"content": "ok"}),
    ])
    resp = await portal_client.post(
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
        json={"message": "hi"},
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    types = [e["type"] for e in events]
    assert types[0] == "run.started"
    assert types[-1] == "run.completed"
    # malformed tool start (no call_id) must not produce an invoked event
    assert all(e.get("call_id") != "" for e in events if e["type"] == "tool.invoked")
