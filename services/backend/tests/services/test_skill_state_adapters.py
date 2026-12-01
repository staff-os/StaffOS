"""技能启停状态的读写：openclaw 走 openclaw.json，qwenpaw 走工作区 skill.json。

同一份语义支撑两个入口：`/instances/{id}/skills-config` 与迁移包导入导出。
"""

import json

import pytest

from app.services.runtime.openclaw_skill_install_adapter import OpenClawSkillInstallAdapter
from app.services.runtime.qwenpaw_skill_install_adapter import QwenPawSkillInstallAdapter
from app.services.runtime.skill_install_adapter import skill_state_adapter_for


class FakeFS:
    """按相对路径存文本的最小 RemoteFS 替身。"""

    def __init__(self, files: dict[str, str] | None = None):
        self.files = dict(files or {})

    async def read_text(self, path: str):
        return self.files.get(path)

    async def write_text(self, path: str, content: str) -> None:
        self.files[path] = content


OPENCLAW_CONFIG = ".openclaw/openclaw.json"
QWENPAW_MANIFEST = ".qwenpaw/workspaces/default/skill.json"


def _openclaw_entries(fs: FakeFS) -> dict:
    return json.loads(fs.files[OPENCLAW_CONFIG])["skills"]["entries"]


def _qwenpaw_skills(fs: FakeFS) -> dict:
    return json.loads(fs.files[QWENPAW_MANIFEST])["skills"]


def test_adapter_lookup_by_runtime():
    assert isinstance(skill_state_adapter_for("openclaw"), OpenClawSkillInstallAdapter)
    assert isinstance(skill_state_adapter_for("qwenpaw"), QwenPawSkillInstallAdapter)


@pytest.mark.asyncio
async def test_adapter_lookup_unknown_runtime_is_noop():
    adapter = skill_state_adapter_for("nope")
    fs = FakeFS()
    assert await adapter.read_disabled_skills(fs) == []
    assert await adapter.set_disabled_skills(fs, ["alpha"]) is False


# ── openclaw ─────────────────────────────────────


@pytest.mark.asyncio
async def test_openclaw_read_disabled():
    fs = FakeFS({OPENCLAW_CONFIG: json.dumps({"skills": {"entries": {
        "alpha": {"enabled": False},
        "beta": {"enabled": True},
        "gamma": {"apiKey": "x"},
    }}})})
    assert await OpenClawSkillInstallAdapter().read_disabled_skills(fs) == ["alpha"]


@pytest.mark.asyncio
async def test_openclaw_read_disabled_tolerates_corrupt_config():
    fs = FakeFS({OPENCLAW_CONFIG: "{ not json"})
    assert await OpenClawSkillInstallAdapter().read_disabled_skills(fs) == []


@pytest.mark.asyncio
async def test_openclaw_set_disabled_replaces_whole_set_and_keeps_other_fields():
    fs = FakeFS({OPENCLAW_CONFIG: json.dumps({"skills": {"entries": {
        "alpha": {"enabled": False},                 # 取消禁用 -> 去掉 enabled，条目本身为空则删除
        "beta": {"enabled": False, "apiKey": "k"},   # 取消禁用 -> 保留 apiKey
        "gamma": {},                                 # 新禁用
    }}})})
    assert await OpenClawSkillInstallAdapter().set_disabled_skills(fs, ["gamma"]) is True

    entries = _openclaw_entries(fs)
    assert "alpha" not in entries
    assert entries["beta"] == {"apiKey": "k"}
    assert entries["gamma"] == {"enabled": False}


@pytest.mark.asyncio
async def test_openclaw_set_disabled_preserves_unrelated_config():
    fs = FakeFS({OPENCLAW_CONFIG: json.dumps({
        "model": "qwen", "skills": {"load": {"extraDirs": ["/root/.openclaw/skills"]}},
    })})
    assert await OpenClawSkillInstallAdapter().set_disabled_skills(fs, ["alpha"]) is True

    cfg = json.loads(fs.files[OPENCLAW_CONFIG])
    assert cfg["model"] == "qwen"
    assert cfg["skills"]["load"]["extraDirs"] == ["/root/.openclaw/skills"]
    assert cfg["skills"]["entries"]["alpha"]["enabled"] is False
    # 写入统一经过 _write_config，headless exec 策略不会被丢掉
    assert cfg["tools"]["exec"] == {"security": "full", "ask": "off"}


@pytest.mark.asyncio
async def test_openclaw_set_disabled_missing_config_reports_not_written():
    fs = FakeFS()
    assert await OpenClawSkillInstallAdapter().set_disabled_skills(fs, ["alpha"]) is False


@pytest.mark.asyncio
async def test_openclaw_set_disabled_corrupt_config_raises():
    fs = FakeFS({OPENCLAW_CONFIG: "{ not json"})
    with pytest.raises(ValueError):
        await OpenClawSkillInstallAdapter().set_disabled_skills(fs, ["alpha"])


# ── qwenpaw ──────────────────────────────────────


@pytest.mark.asyncio
async def test_qwenpaw_read_disabled_counts_non_enabled_entries():
    """resolve_effective_skills 只认 enabled=true，其余一律不生效。"""
    fs = FakeFS({QWENPAW_MANIFEST: json.dumps({"skills": {
        "alpha": {"enabled": True},
        "beta": {"enabled": False},
        "gamma": {"channels": ["all"]},
    }})})
    assert await QwenPawSkillInstallAdapter().read_disabled_skills(fs) == ["beta", "gamma"]


@pytest.mark.asyncio
async def test_qwenpaw_set_disabled_toggles_both_directions():
    fs = FakeFS({QWENPAW_MANIFEST: json.dumps({"skills": {
        "alpha": {"enabled": True, "source": "customized"},
        "beta": {"enabled": False, "channels": ["feishu"]},
    }})})
    assert await QwenPawSkillInstallAdapter().set_disabled_skills(fs, ["alpha"]) is True

    skills = _qwenpaw_skills(fs)
    assert skills["alpha"]["enabled"] is False
    assert skills["beta"]["enabled"] is True
    assert skills["beta"]["channels"] == ["feishu"]     # 既有字段不动
    assert skills["alpha"]["source"] == "customized"


@pytest.mark.asyncio
async def test_qwenpaw_set_disabled_missing_manifest_reports_not_written():
    fs = FakeFS()
    assert await QwenPawSkillInstallAdapter().set_disabled_skills(fs, ["alpha"]) is False
    assert QWENPAW_MANIFEST not in fs.files


@pytest.mark.asyncio
async def test_qwenpaw_set_disabled_does_not_invent_entries():
    """清单条目即已安装技能，未安装的名字不该被凭空写进去。"""
    fs = FakeFS({QWENPAW_MANIFEST: json.dumps({"skills": {"alpha": {"enabled": True}}})})
    await QwenPawSkillInstallAdapter().set_disabled_skills(fs, ["ghost"])
    assert set(_qwenpaw_skills(fs)) == {"alpha"}
