"""工具启停状态的读写：openclaw 走 openclaw.json 的 tools.deny，
qwenpaw 走 agent.json 的 tools.builtin_tools。

支撑 `/instances/{id}/tools-config` 的 GET/PUT。
"""

import json

import pytest

from app.services.runtime.tool_state_adapter import (
    OpenClawToolStateAdapter,
    QwenPawToolStateAdapter,
    tool_state_adapter_for,
)


class FakeFS:
    """按相对路径存文本的最小 RemoteFS 替身。"""

    def __init__(self, files: dict[str, str] | None = None):
        self.files = dict(files or {})

    async def read_text(self, path: str):
        return self.files.get(path)

    async def write_text(self, path: str, content: str) -> None:
        self.files[path] = content


OPENCLAW_CONFIG = ".openclaw/openclaw.json"
QWENPAW_AGENT = ".qwenpaw/workspaces/default/agent.json"
QWENPAW_CONFIG = ".qwenpaw/config.json"


def _catalog(*names: str) -> dict:
    return {n: {"name": n, "enabled": True, "description": f"desc {n}"} for n in names}


def _agent_builtin(fs: FakeFS) -> dict:
    return json.loads(fs.files[QWENPAW_AGENT])["tools"]["builtin_tools"]


def test_adapter_lookup_by_runtime():
    assert isinstance(tool_state_adapter_for("openclaw"), OpenClawToolStateAdapter)
    assert isinstance(tool_state_adapter_for("qwenpaw"), QwenPawToolStateAdapter)


@pytest.mark.asyncio
async def test_adapter_lookup_unknown_runtime_is_noop():
    adapter = tool_state_adapter_for("nope")
    fs = FakeFS()
    state = await adapter.read(fs)
    assert state.deny == [] and state.tools is None
    assert await adapter.write(fs, ["bash"]) is False


# ── openclaw ─────────────────────────────────────


@pytest.mark.asyncio
async def test_openclaw_read_deny_without_catalog():
    """内置工具编译在引擎里，实例上没有清单可读，只返回 deny。"""
    fs = FakeFS({OPENCLAW_CONFIG: json.dumps({"tools": {"deny": ["bash", 1]}})})
    state = await OpenClawToolStateAdapter().read(fs)
    assert state.deny == ["bash"]
    assert state.tools is None


@pytest.mark.asyncio
async def test_openclaw_read_strips_jsonc_comments():
    fs = FakeFS({OPENCLAW_CONFIG: '{\n  // 注释\n  "tools": {"deny": ["bash"]}\n}'})
    assert (await OpenClawToolStateAdapter().read(fs)).deny == ["bash"]


@pytest.mark.asyncio
async def test_openclaw_write_replaces_deny_and_keeps_other_config():
    fs = FakeFS({OPENCLAW_CONFIG: json.dumps({
        "model": "qwen", "tools": {"deny": ["bash"], "exec": {"security": "full"}},
    })})
    assert await OpenClawToolStateAdapter().write(fs, ["web_search"]) is True

    cfg = json.loads(fs.files[OPENCLAW_CONFIG])
    assert cfg["tools"]["deny"] == ["web_search"]
    assert cfg["tools"]["exec"] == {"security": "full"}
    assert cfg["model"] == "qwen"


@pytest.mark.asyncio
async def test_openclaw_write_empty_deny_drops_the_key():
    fs = FakeFS({OPENCLAW_CONFIG: json.dumps({"tools": {"deny": ["bash"]}})})
    assert await OpenClawToolStateAdapter().write(fs, []) is True
    assert "deny" not in json.loads(fs.files[OPENCLAW_CONFIG])["tools"]


@pytest.mark.asyncio
async def test_openclaw_write_missing_config_reports_not_written():
    assert await OpenClawToolStateAdapter().write(FakeFS(), ["bash"]) is False


@pytest.mark.asyncio
async def test_openclaw_write_corrupt_config_raises():
    fs = FakeFS({OPENCLAW_CONFIG: "{ not json"})
    with pytest.raises(ValueError):
        await OpenClawToolStateAdapter().write(fs, ["bash"])


# ── qwenpaw ──────────────────────────────────────


@pytest.mark.asyncio
async def test_qwenpaw_read_catalog_from_agent_json():
    fs = FakeFS({QWENPAW_AGENT: json.dumps({"tools": {"builtin_tools": {
        "read_file": {"enabled": True, "description": "Read file contents"},
        "web_search": {"enabled": False, "description": "Search the web"},
    }}})})
    state = await QwenPawToolStateAdapter().read(fs)

    assert state.deny == ["web_search"]
    assert [(t.name, t.enabled, t.description) for t in state.tools] == [
        ("read_file", True, "Read file contents"),
        ("web_search", False, "Search the web"),
    ]


@pytest.mark.asyncio
async def test_qwenpaw_read_falls_back_to_root_config_catalog():
    """agent.json 未写 tools 时引擎按根 config.json 兜底，清单也应如此。"""
    fs = FakeFS({
        QWENPAW_AGENT: json.dumps({"name": "default"}),
        QWENPAW_CONFIG: json.dumps({"tools": {"builtin_tools": _catalog("read_file", "bash")}}),
    })
    state = await QwenPawToolStateAdapter().read(fs)
    assert [t.name for t in state.tools] == ["read_file", "bash"]
    assert state.deny == []


@pytest.mark.asyncio
async def test_qwenpaw_read_without_any_catalog():
    state = await QwenPawToolStateAdapter().read(FakeFS())
    assert state.tools is None and state.deny == []


@pytest.mark.asyncio
async def test_qwenpaw_write_toggles_both_directions_and_keeps_fields():
    fs = FakeFS({QWENPAW_AGENT: json.dumps({
        "name": "default",
        "tools": {"builtin_tools": {
            "read_file": {"name": "read_file", "enabled": True, "icon": "x"},
            "web_search": {"name": "web_search", "enabled": False},
        }},
    })})
    assert await QwenPawToolStateAdapter().write(fs, ["read_file"]) is True

    builtin = _agent_builtin(fs)
    assert builtin["read_file"]["enabled"] is False
    assert builtin["read_file"]["icon"] == "x"
    assert builtin["web_search"]["enabled"] is True
    assert json.loads(fs.files[QWENPAW_AGENT])["name"] == "default"


@pytest.mark.asyncio
async def test_qwenpaw_write_seeds_full_catalog_when_agent_has_none():
    """只写用户点过的那几个会让其余工具在 agent.json 里消失，必须落完整清单。"""
    fs = FakeFS({
        QWENPAW_AGENT: json.dumps({"name": "default"}),
        QWENPAW_CONFIG: json.dumps({"tools": {"builtin_tools": _catalog("read_file", "bash")}}),
    })
    assert await QwenPawToolStateAdapter().write(fs, ["bash"]) is True

    builtin = _agent_builtin(fs)
    assert set(builtin) == {"read_file", "bash"}
    assert builtin["read_file"]["enabled"] is True
    assert builtin["bash"]["enabled"] is False


@pytest.mark.asyncio
async def test_qwenpaw_write_missing_agent_json_reports_not_written():
    fs = FakeFS({QWENPAW_CONFIG: json.dumps({"tools": {"builtin_tools": _catalog("bash")}})})
    assert await QwenPawToolStateAdapter().write(fs, ["bash"]) is False
    assert QWENPAW_AGENT not in fs.files


@pytest.mark.asyncio
async def test_qwenpaw_write_without_any_catalog_reports_not_written():
    fs = FakeFS({QWENPAW_AGENT: json.dumps({"name": "default"})})
    assert await QwenPawToolStateAdapter().write(fs, ["bash"]) is False


@pytest.mark.asyncio
async def test_qwenpaw_write_corrupt_agent_json_raises():
    fs = FakeFS({QWENPAW_AGENT: "{ not json"})
    with pytest.raises(ValueError):
        await QwenPawToolStateAdapter().write(fs, ["bash"])


# ── 审批策略下发 ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_other_engines_do_not_take_policy():
    """基类默认不支持：多数引擎没有承接事前策略的配置位。"""
    fs = FakeFS({OPENCLAW_CONFIG: "{}"})
    adapter = tool_state_adapter_for("openclaw")
    assert await adapter.write_permission_policy(fs, ["Write"], []) is False
