"""工具启停状态的读写：openclaw 走 openclaw.json 的 tools.deny，
qwenpaw 走 agent.json 的 tools.builtin_tools。

支撑 `/instances/{id}/tools-config` 的 GET/PUT。
"""

import json

import pytest

from app.services.runtime.tool_state_adapter import (
    DataAgentToolStateAdapter,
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


# ── dataagent：permissions 节 ──────────────────────────────

DATAAGENT_SETTINGS = ".data-agent/settings.json"
DATAAGENT_CONFIG = ".data-agent/dataagent.json"


DATAAGENT_MANAGED = (
    ".data-agent/staffos/managed-settings.d/10-staffos.json"
)


def _perms(fs: FakeFS) -> dict:
    return json.loads(fs.files[DATAAGENT_SETTINGS]).get("permissions", {})


def _managed_perms(fs: FakeFS) -> dict:
    return json.loads(fs.files[DATAAGENT_MANAGED]).get("permissions", {})


def test_dataagent_adapter_lookup():
    assert isinstance(tool_state_adapter_for("dataagent"), DataAgentToolStateAdapter)


@pytest.mark.asyncio
async def test_dataagent_write_creates_settings_when_absent():
    """settings.json 不是引擎预置的，照 openclaw 那样「文件不在就不写」会让权限
    配置永远落不下去。"""
    fs = FakeFS()
    assert await DataAgentToolStateAdapter().write(fs, ["WebFetch"]) is True
    assert _perms(fs)["deny"] == ["WebFetch"]


@pytest.mark.asyncio
async def test_dataagent_write_keeps_pattern_rules():
    """deny 是平台的工具禁用集，只覆盖纯工具名那一部分。

    用户或模板写的 Bash(rm -rf *) 这类细粒度规则不在平台的表达范围内，
    全量覆盖会把它们悄悄抹掉。
    """
    fs = FakeFS({DATAAGENT_SETTINGS: json.dumps({
        "permissions": {"deny": ["OldTool", "Bash(rm -rf *)", "Write(/etc/**)"]},
    })})
    await DataAgentToolStateAdapter().write(fs, ["WebFetch"])
    assert _perms(fs)["deny"] == ["WebFetch", "Bash(rm -rf *)", "Write(/etc/**)"]


@pytest.mark.asyncio
async def test_dataagent_read_ignores_pattern_rules():
    """带 pattern 的不是「被禁用的工具」，报成工具名会让下一次 write 把它当工具写回。"""
    fs = FakeFS({DATAAGENT_SETTINGS: json.dumps({
        "permissions": {"deny": ["WebFetch", "Bash(rm -rf *)"]},
    })})
    state = await DataAgentToolStateAdapter().read(fs)
    assert state.deny == ["WebFetch"]
    assert state.tools is None


@pytest.mark.asyncio
async def test_dataagent_empty_deny_drops_the_key():
    fs = FakeFS({DATAAGENT_SETTINGS: json.dumps({
        "permissions": {"deny": ["WebFetch"], "ask": ["Write"]},
    })})
    await DataAgentToolStateAdapter().write(fs, [])
    assert "deny" not in _perms(fs)
    assert _perms(fs)["ask"] == ["Write"]


@pytest.mark.asyncio
async def test_dataagent_write_preserves_unrelated_settings():
    """settings.json 里还有 model、hooks、env 等等，权限下发不该动它们。"""
    fs = FakeFS({DATAAGENT_SETTINGS: json.dumps({
        "model": "qwen3", "env": {"FOO": "1"},
    })})
    await DataAgentToolStateAdapter().write(fs, ["WebFetch"])
    cfg = json.loads(fs.files[DATAAGENT_SETTINGS])
    assert cfg["model"] == "qwen3" and cfg["env"] == {"FOO": "1"}


@pytest.mark.asyncio
async def test_dataagent_policy_writes_ask_and_allow():
    fs = FakeFS()
    written = await DataAgentToolStateAdapter().write_permission_policy(
        fs, ["Write", "Bash"], ["Read"],
    )
    assert written is True
    assert _perms(fs) == {"ask": ["Bash", "Write"], "allow": ["Read"]}


@pytest.mark.asyncio
async def test_dataagent_policy_is_full_overwrite():
    """策略是平台的事前声明，引擎侧不该有平台不知道的第三方来源。"""
    fs = FakeFS({DATAAGENT_SETTINGS: json.dumps({
        "permissions": {"ask": ["Stale"], "allow": ["AlsoStale"], "deny": ["Keep"]},
    })})
    await DataAgentToolStateAdapter().write_permission_policy(fs, ["Write"], [])
    perms = _perms(fs)
    assert perms["ask"] == ["Write"]
    assert "allow" not in perms
    # deny 是另一个维度，策略下发不该碰它。
    assert perms["deny"] == ["Keep"]


@pytest.mark.asyncio
async def test_dataagent_policy_skips_rules_the_engine_rejects():
    """引擎会静默剔除非法规则，让一条策略悄悄少掉；这里先拦下来并记日志。"""
    fs = FakeFS()
    await DataAgentToolStateAdapter().write_permission_policy(
        fs, ["Write", "Bad((", " Spaced "], [],
    )
    assert _perms(fs)["ask"] == ["Write"]


# ── dataagent：托管级落点（P1-B-2） ─────────────────────────
#
# entrypoint 把 /etc/dataagent/managed-settings.d 软链到数据目录里的同名目录，
# 于是 RemoteFS 写得进引擎的 policySettings —— 那一档引擎自己的编辑 UI 改不到。
# 在 1.4.9 镜像上实测过：写进去的 deny/ask/allow 全部以 source=policySettings
# 出现在 loadAllPermissionRulesFromDisk() 的结果里。


@pytest.mark.asyncio
async def test_dataagent_deny_also_lands_in_the_managed_drop_in():
    fs = FakeFS()
    await DataAgentToolStateAdapter().write(fs, ["WebFetch"])

    assert _managed_perms(fs)["deny"] == ["WebFetch"]


@pytest.mark.asyncio
async def test_dataagent_managed_drop_in_excludes_user_pattern_rules():
    """把用户写的规则抬到一个他自己改不掉的档位上，是替他做了没要的决定。"""
    fs = FakeFS({DATAAGENT_SETTINGS: json.dumps({
        "permissions": {"deny": ["Bash(rm -rf *)"]},
    })})
    await DataAgentToolStateAdapter().write(fs, ["WebFetch"])

    # 用户级仍然两条都在（合并），托管级只有平台自己那一条。
    assert _perms(fs)["deny"] == ["WebFetch", "Bash(rm -rf *)"]
    assert _managed_perms(fs)["deny"] == ["WebFetch"]


@pytest.mark.asyncio
async def test_dataagent_policy_also_lands_in_the_managed_drop_in():
    fs = FakeFS()
    await DataAgentToolStateAdapter().write_permission_policy(
        fs, ["Bash"], ["Read"],
    )

    assert _managed_perms(fs) == {"ask": ["Bash"], "allow": ["Read"]}


@pytest.mark.asyncio
async def test_dataagent_managed_keys_are_updated_not_overwritten():
    """deny 与 ask/allow 由两个入口分别下发，整份覆盖会让后写的抹掉先写的。"""
    adapter = DataAgentToolStateAdapter()
    fs = FakeFS()
    await adapter.write(fs, ["WebFetch"])
    await adapter.write_permission_policy(fs, ["Bash"], [])

    assert _managed_perms(fs) == {"deny": ["WebFetch"], "ask": ["Bash"]}


@pytest.mark.asyncio
async def test_dataagent_clearing_the_policy_clears_the_managed_copy():
    adapter = DataAgentToolStateAdapter()
    fs = FakeFS()
    await adapter.write(fs, ["WebFetch"])
    await adapter.write(fs, [])

    assert _managed_perms(fs) == {}


@pytest.mark.asyncio
async def test_dataagent_broken_managed_file_does_not_fail_the_write():
    """托管级是附加的一层，为了它把整次策略下发判成失败是本末倒置。"""
    fs = FakeFS({DATAAGENT_MANAGED: "{ 这不是 JSON"})
    assert await DataAgentToolStateAdapter().write(fs, ["WebFetch"]) is True

    assert _perms(fs)["deny"] == ["WebFetch"]
    assert _managed_perms(fs)["deny"] == ["WebFetch"]


@pytest.mark.asyncio
async def test_dataagent_managed_file_carries_nothing_but_permissions():
    """这份文件整个属于平台，不该顺手带上别的托管配置。"""
    fs = FakeFS()
    await DataAgentToolStateAdapter().write(fs, ["WebFetch"])

    assert set(json.loads(fs.files[DATAAGENT_MANAGED])) == {"permissions"}


@pytest.mark.asyncio
async def test_dataagent_still_writes_the_user_level_copy():
    """老镜像里没有那条软链，只写托管级会让策略在滚动升级完成前静默失效。"""
    fs = FakeFS()
    await DataAgentToolStateAdapter().write(fs, ["WebFetch"])

    assert DATAAGENT_SETTINGS in fs.files


@pytest.mark.asyncio
async def test_dataagent_mcp_roundtrip():
    fs = FakeFS({DATAAGENT_CONFIG: json.dumps({"mcpServers": {}, "theme": "dark"})})
    adapter = DataAgentToolStateAdapter()
    assert await adapter.write_mcp_servers(fs, [
        {"name": "github", "transport": "stdio", "command": "npx",
         "args": ["-y", "gh"], "env": {"T": "x"}, "is_active": True},
        {"name": "off", "transport": "stdio", "command": "no", "is_active": False},
    ]) is True
    cfg = json.loads(fs.files[DATAAGENT_CONFIG])
    assert cfg["theme"] == "dark"          # 不相干的键原样保留
    assert list(cfg["mcpServers"]) == ["github"]   # 停用的不写入

    servers = await adapter.read_mcp_servers(fs)
    assert [s["name"] for s in servers] == ["github"]
    assert servers[0]["args"] == ["-y", "gh"]


@pytest.mark.asyncio
async def test_dataagent_mcp_needs_the_engine_to_have_started_once():
    """dataagent.json 由引擎首次启动时创建，造空壳会跟它的初始化抢文件。"""
    assert await DataAgentToolStateAdapter().write_mcp_servers(FakeFS(), []) is False


@pytest.mark.asyncio
async def test_other_engines_do_not_take_policy():
    """基类默认不支持：多数引擎没有承接事前策略的配置位。"""
    fs = FakeFS({OPENCLAW_CONFIG: "{}"})
    adapter = tool_state_adapter_for("openclaw")
    assert await adapter.write_permission_policy(fs, ["Write"], []) is False
