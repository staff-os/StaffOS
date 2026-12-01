"""验证技能接口及兼容字段的契约。

以下接口的字段需要与调用方一致：
``RegistrySkillItem`` 少一个 ``parent_skill_id``（技能市场列表 500）、
``AddAgentRequest`` 还叫 ``install_gene_slugs`` 而 service 读 ``install_skill_slugs``
（拉人进群必抛 AttributeError）、preset JSON 的键跟 ORM 列对不上（技能装配静默丢失）、
openclaw 插件还打 ``/genes``（后端只有 ``/skills``）。

这一组用例覆盖的正是「一边改了另一边没改」这类错位，尽量走纯文本/纯构造，不碰 DB。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_ROOT = Path(__file__).resolve().parents[1]
PRESET_WORKSPACE_DIR = BACKEND_ROOT / "app" / "presets" / "workspace_templates"


# ── 聚合器 item → 前端 dict ────────────────────────

def test_registry_item_carries_every_field_the_serializer_reads():
    """``_registry_item_to_dict`` 逐字段取属性，缺一个就是一次 500。"""
    from app.services.registry_adapter import RegistrySkillItem
    from app.services.skill_service import _registry_item_to_dict

    payload = _registry_item_to_dict(RegistrySkillItem(slug="s", name="S"))
    assert payload["slug"] == "s"
    assert payload["parent_skill_id"] is None


def test_registry_item_rejects_unknown_fields():
    """改名遗漏要在构造点就报错，而不是等消费方属性访问时才炸。"""
    from pydantic import ValidationError

    from app.services.registry_adapter import RegistrySkillItem

    with pytest.raises(ValidationError):
        RegistrySkillItem(slug="s", name="S", parent_gene_id="x")


def test_local_adapter_maps_parent_skill_id():
    """本地行的 ``parent_skill_id`` 要真的传下去，不能被 extra 悄悄吞掉。"""
    src = (BACKEND_ROOT / "app" / "services" / "local_adapter.py").read_text(encoding="utf-8")
    assert "parent_skill_id=skill.parent_skill_id" in src


# ── 请求体字段名 vs service 读取 ──────────────────

def test_add_agent_request_field_matches_what_the_service_reads():
    from app.schemas.workspace import AddAgentRequest

    req = AddAgentRequest(instance_id="i")
    assert req.install_skill_slugs == []


def test_instance_template_request_fields_match_the_service():
    from app.schemas.instance_template import (
        InstanceTemplateCreate,
        InstanceTemplateInfo,
        InstanceTemplateUpdate,
        TemplateItemRef,
    )

    assert "skill_slugs" in InstanceTemplateCreate.model_fields
    assert "skill_slugs" in InstanceTemplateUpdate.model_fields
    assert "skill_slugs" in InstanceTemplateInfo.model_fields
    assert "skill_count" in TemplateItemRef.model_fields


# ── preset JSON vs ORM 列 / 部署流水线 ─────────────

@pytest.mark.parametrize("preset", sorted(p.name for p in PRESET_WORKSPACE_DIR.glob("*.json")))
def test_workspace_preset_keys_match_the_orm_columns(preset: str):
    """``seed`` 按 ``skill_assignments`` 取，``agent_specs`` 按 ``skill_slugs`` 装技能。"""
    data = json.loads((PRESET_WORKSPACE_DIR / preset).read_text(encoding="utf-8"))
    assert "gene_assignments" not in data, f"{preset}: seed 读的是 skill_assignments"
    assert "skill_assignments" in data
    for spec in data.get("agent_specs") or []:
        assert "gene_slugs" not in spec, f"{preset}: 部署流水线读的是 skill_slugs"


# ── 引擎侧调的后端路径 ─────────────────────────────

_ENGINE_CALLERS = [
    REPO_ROOT / "plugins" / "channel-staffos" / "src" / "tools.ts",
    REPO_ROOT / "bridges" / "qwenpaw" / "tools.py",
    REPO_ROOT / "bridges" / "hermes" / "src" / "hermes_staffos_bridge" / "plugin.py",
    BACKEND_ROOT / "app" / "data" / "skill_scripts" / "staffos_skill_discovery.py",
]


@pytest.mark.parametrize("path", _ENGINE_CALLERS, ids=lambda p: p.name)
def test_engine_side_callers_do_not_target_the_old_skill_routes(path: Path):
    """后端只有 ``/skills``；打 ``/genes`` 或 ``/genomes`` 的调用方拿到的都是 404。"""
    if not path.exists():
        pytest.skip(f"{path} 不在当前发布包里")
    text = path.read_text(encoding="utf-8")
    stale = re.findall(r"/gen(?:es|omes)\b", text)
    assert not stale, f"{path.name} 仍在调已下线的路由: {sorted(set(stale))}"


@pytest.mark.parametrize("path", _ENGINE_CALLERS, ids=lambda p: p.name)
def test_engine_side_callers_post_skill_slug(path: Path):
    """安装接口的请求体键是 ``skill_slug``，``gene_slug`` 会被 pydantic 忽略掉。"""
    if not path.exists():
        pytest.skip(f"{path} 不在当前发布包里")
    assert "gene_slug" not in path.read_text(encoding="utf-8")


def test_learning_channel_reads_the_slug_the_backend_sends():
    """学习/遗忘任务下发的是 ``skill_slug``，插件读 ``gene_slug`` 会得到 undefined。"""
    types_ts = REPO_ROOT / "plugins" / "channel-learning" / "src" / "types.ts"
    if not types_ts.exists():
        pytest.skip("plugins/ 不在当前发布包里")
    assert "gene_slug" not in types_ts.read_text(encoding="utf-8")


# ── 学习任务 payload 的键 ──────────────────────────
#
# 后端与实例上的插件各自发版，升级不同步，所以这组键走「后端双写、消费方回退」
# 的过渡方案：后端同时发 skill_* 与 gene_*，三端读 skill_* 并回退 gene_*。两侧都
# 铺开后可以把 gene_* 一起删掉——届时这几条用例会指出该删哪里。

_SKILL_SERVICE = BACKEND_ROOT / "app" / "services" / "skill_service.py"


def test_backend_writes_both_the_new_and_the_legacy_content_keys():
    """存量插件只认 gene_content / gene_meta，后端升级后不能把它们饿死。"""
    src = _SKILL_SERVICE.read_text(encoding="utf-8")
    for key in ('"skill_content": skill_content', '"gene_content": skill_content',
                '"skill_meta": skill_meta', '"gene_meta": skill_meta'):
        assert key in src, f"学习任务 payload 少了 {key}"


def test_creation_callback_accepts_both_meta_spellings():
    """反过来：存量插件回填的还是 gene_name / gene_description。"""
    src = _SKILL_SERVICE.read_text(encoding="utf-8")
    assert 'meta.get("skill_name") or meta.get("gene_name")' in src
    assert 'meta.get("skill_description") or meta.get("gene_description")' in src


@pytest.mark.parametrize(
    "path, expected",
    [
        (REPO_ROOT / "plugins" / "channel-learning" / "src" / "channel.ts",
         'task.skill_content ?? task.gene_content'),
        (REPO_ROOT / "bridges" / "hermes" / "src" / "hermes_staffos_bridge" / "hermes_channel.py",
         'task.get("skill_content") or task.get("gene_content")'),
    ],
    ids=["channel-learning", "hermes"],
)
def test_engine_side_reads_the_new_key_first(path: Path, expected: str):
    if not path.exists():
        pytest.skip(f"{path} 不在当前发布包里")
    assert expected in path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "path",
    [
        REPO_ROOT / "plugins" / "channel-learning" / "src" / "channel.ts",
        REPO_ROOT / "bridges" / "hermes" / "src" / "hermes_staffos_bridge" / "hermes_channel.py",
    ],
    ids=["channel-learning", "hermes"],
)
def test_creation_prompts_ask_for_the_new_meta_keys(path: Path):
    """提示词是这批 meta 键的唯一来源，写旧名模型就照着回旧名。"""
    if not path.exists():
        pytest.skip(f"{path} 不在当前发布包里")
    text = path.read_text(encoding="utf-8")
    assert "skill_name" in text
    assert "gene_name" not in text
    assert "gene_description" not in text


# ── 通用助手 ───────────────────────────────────────

def test_general_assistant_requires_the_search_skill():
    """「自己做」的第一档就是查事实，检索能力不能是可选项。"""
    spec = json.loads(
        (BACKEND_ROOT / "app" / "presets" / "agent_templates" / "general_assistant.json")
        .read_text(encoding="utf-8")
    )
    search = [s for s in spec["skills"] if s["slug"] == "multi-search-engine"]
    assert search, "通用助手模板里没有 multi-search-engine"
    assert search[0]["required"] is True
