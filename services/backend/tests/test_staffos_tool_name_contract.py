"""锁住 staffos 工具名的跨语言契约。

`tools.allow` 里的名字是**引擎侧注册的工具名**，写错了实例里就没有对应工具。
注册点分散在三个独立发版的产物里（openclaw 插件、hermes bridge、qwenpaw bridge），
此用例检查各注册点的工具标识一致。

纯文本/AST 解析，不 import 后端模块，Windows 上也能跑。
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_ROOT = Path(__file__).resolve().parents[1]

PLUGIN_DIR = REPO_ROOT / "plugins" / "channel-staffos"
PLUGIN_TOOLS_TS = PLUGIN_DIR / "src" / "tools.ts"
PLUGIN_MANIFEST = PLUGIN_DIR / "openclaw.plugin.json"

# 引擎内置工具，不由 staffos 插件注册，但同样要进 allow
ENGINE_BUILTIN_TOOLS = {"web_fetch", "exec"}

pytestmark = pytest.mark.skipif(
    not PLUGIN_TOOLS_TS.exists(),
    reason="仓库外发布场景下 plugins/ 可能不在，跳过跨语言比对",
)


def _backend_tool_names() -> tuple[str, ...]:
    """从源码里 AST 取常量，避开 app.* 的 import 链（fcntl 在 Windows 上不可用）。"""
    src = (BACKEND_ROOT / "app" / "services" / "llm_config_service.py").read_text(encoding="utf-8")
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "STAFFOS_TOOL_NAMES" for t in node.targets
        ):
            return tuple(ast.literal_eval(node.value))
    raise AssertionError("llm_config_service.py 里找不到 STAFFOS_TOOL_NAMES")


def _plugin_declared_tools() -> set[str]:
    return set(json.loads(PLUGIN_MANIFEST.read_text(encoding="utf-8"))["contracts"]["tools"])


def _plugin_registered_tools() -> set[str]:
    ts = PLUGIN_TOOLS_TS.read_text(encoding="utf-8")
    return set(re.findall(r'name:\s*"(staffos_[a-z_]+)"', ts))


def test_allow_list_only_contains_tools_the_engine_actually_registers() -> None:
    """allow 里的每个名字都得有注册点，否则实例上就是个查无此工具的空条目。"""
    extra = set(_backend_tool_names()) - ENGINE_BUILTIN_TOOLS - _plugin_declared_tools()
    assert not extra, f"tools.allow 里这些名字 openclaw 插件没有注册: {sorted(extra)}"


def test_plugin_manifest_matches_plugin_registrations() -> None:
    """openclaw.plugin.json 的 contracts.tools 与 tools.ts 的实际注册要逐字一致。"""
    assert _plugin_declared_tools() == _plugin_registered_tools()


def test_bridges_register_the_same_discovery_tool_name() -> None:
    """hermes / qwenpaw bridge 不吃 tool_allow，但工具名要跨引擎一致，
    否则同一个技能提示词换个引擎就调不动。"""
    expected = "staffos_gene_discovery"
    assert expected in _plugin_registered_tools()

    hermes = REPO_ROOT / "bridges" / "hermes" / "src" / "hermes_staffos_bridge" / "plugin.py"
    qwenpaw = REPO_ROOT / "bridges" / "qwenpaw" / "tools.py"
    for path in (hermes, qwenpaw):
        if not path.exists():
            pytest.skip(f"{path} 不存在")
        assert expected in path.read_text(encoding="utf-8"), f"{path.name} 未注册 {expected}"


def test_seeded_skill_pack_templates_are_reachable_and_reference_real_tools() -> None:
    """种子模板路径 + 模板里的 tool_allow 一起锁。

    重命名给 data/skill_templates/ 加了一层 skill_pack_templates/，main.py 的
    _seed_dir 没跟上，整个种子循环静默 continue 了。
    """
    main_src = (BACKEND_ROOT / "app" / "main.py").read_text(encoding="utf-8")
    seed_dir = BACKEND_ROOT / "app" / "data" / "skill_templates" / "skill_pack_templates"
    assert '_seed_dir = _data_dir / "skill_templates" / "skill_pack_templates"' in main_src
    assert '_scripts_dir = _data_dir / "skill_scripts"' in main_src

    listed = re.search(r"_skill_files = \[(.*?)\]", main_src, re.S)
    assert listed
    known = _plugin_declared_tools() | ENGINE_BUILTIN_TOOLS
    checked = 0
    for fname in re.findall(r'"([^"]+\.json)"', listed.group(1)):
        tpl_path = seed_dir / fname
        if not tpl_path.exists():
            continue  # 已下线的模板
        checked += 1
        manifest = json.loads(tpl_path.read_text(encoding="utf-8")).get("manifest", {})
        for tool in manifest.get("tool_allow", []):
            assert tool in known, f"{fname} 的 tool_allow 引用了未注册的工具 {tool}"
    assert checked, "一个种子模板都没找到，_seed_dir 大概又指错了"
