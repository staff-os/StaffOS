from __future__ import annotations

import asyncio
import json

import pytest


def _run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


@pytest.fixture()
def cfg(tools_module):
    return tools_module.ToolConfig(
        api_url="http://api",
        token="tok",
        workspace_id="ws-1",
        instance_id="inst-1",
        workspace_root=tools_module.Path("."),
    )


class _Recorder:
    """Captures HTTP calls and returns a canned payload."""

    def __init__(self, payload=None):
        self.calls: list[tuple[str, str, dict | None]] = []
        self.payload = payload if payload is not None else {"ok": True}

    async def __call__(self, cfg, path, *, method="GET", body=None):
        self.calls.append((method, path, body))
        return self.payload


# ── config resolution ────────────────────────────────────────────────


def test_resolve_workspace_id_strips_prefix(tools_module, monkeypatch):
    monkeypatch.setenv("STAFFOS_WORKSPACE_ID", "workspace:ws-9")
    assert tools_module._resolve_workspace_id() == "ws-9"
    monkeypatch.setenv("STAFFOS_WORKSPACE_ID", "ws-plain")
    assert tools_module._resolve_workspace_id() == "ws-plain"


def test_resolve_tool_config_reads_env(tools_module, monkeypatch):
    monkeypatch.setenv("STAFFOS_API_URL", "http://backend:4510/api/v1/")
    monkeypatch.setenv("STAFFOS_TOKEN", "secret")
    monkeypatch.setenv("STAFFOS_INSTANCE_ID", "inst-7")
    monkeypatch.setenv("STAFFOS_WORKSPACE_ID", "ws-7")
    cfg = tools_module._resolve_tool_config()
    assert cfg.api_url == "http://backend:4510/api/v1"
    assert cfg.token == "secret"
    assert cfg.instance_id == "inst-7"
    assert cfg.workspace_id == "ws-7"


# ── guards ───────────────────────────────────────────────────────────


def test_blackboard_requires_workspace(tools_module):
    empty = tools_module.ToolConfig("http://api", "", "", "", tools_module.Path("."))
    out = json.loads(_run(tools_module._run_blackboard(empty, {"action": "get_blackboard"})))
    assert out["error"] is True
    assert "Workspace context" in out["message"]


def test_collaboration_requires_instance(tools_module):
    cfg = tools_module.ToolConfig("http://api", "", "ws-1", "", tools_module.Path("."))
    out = json.loads(_run(tools_module._run_collaboration(cfg, {"action": "send_message"})))
    assert out["error"] is True
    assert "INSTANCE_ID" in out["message"]


# ── endpoint shaping ─────────────────────────────────────────────────


def test_blackboard_create_task_posts_expected_body(tools_module, cfg, monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(tools_module, "_bb_api_fetch", rec)
    _run(tools_module._run_blackboard(cfg, {
        "action": "create_task", "title": "T", "priority": "high",
    }))
    method, path, body = rec.calls[0]
    assert method == "POST"
    assert path == "/workspaces/ws-1/blackboard/tasks"
    assert body["title"] == "T"
    assert body["priority"] == "high"


def test_blackboard_unknown_action(tools_module, cfg, monkeypatch):
    monkeypatch.setattr(tools_module, "_bb_api_fetch", _Recorder())
    out = json.loads(_run(tools_module._run_blackboard(cfg, {"action": "nope"})))
    assert out == {"error": "Unknown action: nope"}


def test_collaboration_send_prefixes_bare_target(tools_module, cfg, monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(tools_module, "_api_fetch", rec)
    _run(tools_module._run_collaboration(cfg, {
        "action": "send_message", "target": "alice", "text": "hi",
    }))
    _, path, body = rec.calls[0]
    assert path == "/workspaces/ws-1/collaboration/send"
    assert body["target"] == "agent:alice"


def test_shared_files_mkdir_rejects_dotdot(tools_module, cfg, monkeypatch):
    monkeypatch.setattr(tools_module, "_bb_api_fetch", _Recorder())
    out = json.loads(_run(tools_module._run_shared_files(cfg, {
        "action": "mkdir", "path": "/a/../b",
    })))
    assert "must not contain" in out["error"]


def test_gene_discovery_search_builds_query(tools_module, cfg, monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(tools_module, "_api_fetch", rec)
    _run(tools_module._run_gene_discovery(cfg, {
        "action": "search_genes", "keyword": "sql",
    }))
    _, path, _body = rec.calls[0]
    assert path == "/skills?keyword=sql"


def test_topology_neighbors_bfs(tools_module, cfg, monkeypatch):
    topo = {"data": {
        "nodes": [
            {"entity_id": "inst-1", "hex_q": 0, "hex_r": 0, "node_type": "agent"},
            {"hex_q": 1, "hex_r": 0, "node_type": "corridor"},
            {"entity_id": "inst-2", "hex_q": 2, "hex_r": 0, "node_type": "agent"},
        ],
        "edges": [
            {"a_q": 0, "a_r": 0, "b_q": 1, "b_r": 0},
            {"a_q": 1, "a_r": 0, "b_q": 2, "b_r": 0},
        ],
    }}

    async def _fetch(cfg, path, *, method="GET", body=None):
        return topo

    monkeypatch.setattr(tools_module, "_api_fetch", _fetch)
    out = json.loads(_run(tools_module._run_topology(cfg, {"action": "get_my_neighbors"})))
    assert [n.get("entity_id") for n in out] == ["inst-2"]


# ── wrapping / registration ──────────────────────────────────────────


def test_public_tool_returns_toolresponse(tools_module, monkeypatch):
    monkeypatch.setenv("STAFFOS_WORKSPACE_ID", "ws-1")
    monkeypatch.setenv("STAFFOS_INSTANCE_ID", "inst-1")
    monkeypatch.setattr(tools_module, "_api_fetch", _Recorder(payload={"members": []}))
    resp = _run(tools_module.staffos_topology(action="get_members"))
    assert resp.content[0].text
    assert json.loads(resp.content[0].text) == {"members": []}


class _FakeApi:
    def __init__(self):
        self.registered: list[tuple[str, bool]] = []
        self.modes: list[type] = []

    def register_tool(self, name, func, description="", icon="", enabled=False):
        self.registered.append((name, enabled))

    def register_mode(self, mode_cls):
        self.modes.append(mode_cls)


def test_register_tools_enables_all_ten(tools_module):
    api = _FakeApi()
    count = tools_module.register_tools(api)
    assert count == 10
    assert all(enabled for _, enabled in api.registered)
    assert ("staffos_blackboard", True) in api.registered
    assert ("staffos_knowledge", True) in api.registered


def test_register_tools_contributes_descriptors_to_workspace_registry(tools_module):
    """register_tool alone only writes config; the toolkit reads ToolRegistry."""
    api = _FakeApi()
    tools_module.register_tools(api)

    assert len(api.modes) == 1
    descs = api.modes[0]().tools()
    assert {d.name for d in descs} == {f.__name__ for f, _ in tools_module.TOOL_SPECS}
    knowledge = next(d for d in descs if d.name == "staffos_knowledge")
    assert knowledge.func is tools_module.staffos_knowledge
    assert knowledge.enabled_by_default is True
    assert knowledge.requires_modes == ()


def test_register_tools_survives_api_without_register_mode(tools_module):
    """Older plugin APIs must not break channel registration."""

    class LegacyApi:
        def __init__(self):
            self.registered = []

        def register_tool(self, name, func, description="", icon="", enabled=False):
            self.registered.append(name)

    assert tools_module.register_tools(LegacyApi()) == 10
