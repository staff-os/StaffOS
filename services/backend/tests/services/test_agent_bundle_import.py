import io
import json
import types
import zipfile
from contextlib import asynccontextmanager

import pytest

from app.core.exceptions import BadRequestError
from app.services import agent_bundle_service as svc


def _make_bundle():
    """Build a real bundle via Plan 1's exporter to round-trip against."""
    skill_entries = {"alpha/SKILL.md": b"# Alpha", "alpha/scripts/run.py": b"print(1)"}
    memory_entries = {"AGENTS.md": b"persona", "memory/notes.md": b"note"}
    skills = [{"skill": {"slug": "alpha-skill", "name": "alpha", "version": "1.0.0",
                       "source": "official", "category": "tools"}}]
    agent = {"display_name": "小安", "label": "安全分析师", "description": "d",
             "style": "calm", "theme_color": "#36f", "avatar_url": None}
    return svc.build_export_bundle(
        agent=agent, skills=skills, skill_entries=skill_entries,
        memory_entries=memory_entries, disabled=["beta"],
        source={"edition": "ce", "instance_id": "i1", "runtime": "openclaw"},
    )


def test_parse_bundle_roundtrip():
    parsed = svc.parse_bundle(_make_bundle())
    assert parsed["manifest"]["format_version"] == 1
    # skill files grouped by skill_name, ready for create_skill
    alpha_files = {f["path"]: f for f in parsed["skill_files_by_name"]["alpha"]}
    assert alpha_files["SKILL.md"]["content"] == "# Alpha"
    assert alpha_files["scripts/run.py"]["content"] == "print(1)"
    # memory as raw bytes keyed by home-relative path
    assert parsed["memory"]["AGENTS.md"] == b"persona"
    assert parsed["memory"]["memory/notes.md"] == b"note"


def test_parse_bundle_rejects_unknown_version():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format_version": 99}))
    with pytest.raises(BadRequestError):
        svc.parse_bundle(buf.getvalue())


def test_parse_bundle_rejects_missing_manifest():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("skills/x/SKILL.md", b"x")
    with pytest.raises(BadRequestError):
        svc.parse_bundle(buf.getvalue())


def test_bundle_summary_shape():
    parsed = svc.parse_bundle(_make_bundle())
    summary = svc.bundle_summary(parsed["manifest"])
    assert summary["agent"]["display_name"] == "小安"
    assert summary["format_version"] == 1
    assert any(s["skill_name"] == "alpha" for s in summary["skills"])
    assert any(m["path"] == "AGENTS.md" for m in summary["memory"])


@pytest.mark.asyncio
async def test_apply_bundle_orchestrates(monkeypatch):
    content = _make_bundle()  # skill "alpha" (slug alpha-skill in manifest), memory 2 files

    writes: dict[str, bytes] = {}

    class FakeFS:
        async def write_binary(self, path, data):
            writes[path] = data
        async def read_text(self, path):
            return None  # no openclaw.json -> disabled step is best-effort skipped

    @asynccontextmanager
    async def fake_remote_fs(instance, db):
        yield FakeFS()
    monkeypatch.setattr(svc, "remote_fs", fake_remote_fs)

    # skill_service stubs
    from app.services import skill_service
    created: list[str] = []
    installed: list[str] = []

    async def fake_get_skill_by_slug(db, slug):
        return None  # nothing exists -> create path
    async def fake_create_skill(db, req, user_id=None):
        created.append(req.slug)
        return {"id": "g1", "slug": req.slug}
    async def fake_install_skill(db, instance_id, skill_slug):
        installed.append(skill_slug)
        return {"status": "installing"}
    monkeypatch.setattr(skill_service, "get_skill_by_slug", fake_get_skill_by_slug)
    monkeypatch.setattr(skill_service, "create_skill", fake_create_skill)
    monkeypatch.setattr(skill_service, "install_skill", fake_install_skill)

    instance = types.SimpleNamespace(
        id="i1", runtime="openclaw",
        agent_display_name=None, agent_label=None, agent_description=None,
        agent_style=None, agent_theme_color=None, agent_avatar_url=None,
    )

    class FakeDB:
        async def commit(self): pass
    report = await svc.apply_bundle_to_instance(
        instance, FakeDB(), content, user_id="u1",
    )

    assert instance.agent_display_name == "小安"
    assert instance.agent_label == "安全分析师"
    # memory written under home root
    assert writes[".openclaw/AGENTS.md"] == b"persona"
    assert writes[".openclaw/memory/notes.md"] == b"note"
    # skill: manifest slug is "alpha-skill" (from skills metadata), created then installed
    assert created == ["alpha-skill"]
    assert installed == ["alpha-skill"]
    assert report["skills"]["created"] == ["alpha-skill"]
    assert report["skills"]["installed"] == ["alpha-skill"]
    assert report["memory_written"] == 2
    assert report["persona_applied"] is True


@pytest.mark.asyncio
async def test_apply_bundle_qwenpaw_writes_workspace_and_disables_after_install(monkeypatch):
    """qwenpaw：记忆落到 workspace 目录，禁用状态在技能安装完成后回放到 skill.json。"""
    content = _make_bundle()  # disabled=["beta"]
    ws = ".qwenpaw/workspaces/default"

    writes: dict[str, bytes] = {}
    texts: dict[str, str] = {}
    order: list[str] = []

    class FakeFS:
        async def write_binary(self, path, data):
            writes[path] = data
        async def write_text(self, path, content):
            texts[path] = content
            order.append("disable")
        async def read_text(self, path):
            if path == f"{ws}/skill.json":
                return json.dumps({"skills": {"beta": {"enabled": True, "channels": ["all"]}}})
            return None

    @asynccontextmanager
    async def fake_remote_fs(instance, db):
        yield FakeFS()
    monkeypatch.setattr(svc, "remote_fs", fake_remote_fs)

    from app.services import skill_service
    async def fake_get_skill_by_slug(db, slug):
        return types.SimpleNamespace(id="g", slug=slug)
    async def fake_install_skill(db, instance_id, skill_slug):
        order.append("install")
        return {}
    monkeypatch.setattr(skill_service, "get_skill_by_slug", fake_get_skill_by_slug)
    monkeypatch.setattr(skill_service, "install_skill", fake_install_skill)

    instance = types.SimpleNamespace(
        id="i1", runtime="qwenpaw",
        agent_display_name=None, agent_label=None, agent_description=None,
        agent_style=None, agent_theme_color=None, agent_avatar_url=None,
    )
    class FakeDB:
        async def commit(self): pass
    report = await svc.apply_bundle_to_instance(
        instance, FakeDB(), content, user_id="u1",
    )

    assert writes[f"{ws}/AGENTS.md"] == b"persona"
    assert writes[f"{ws}/memory/notes.md"] == b"note"
    assert report["memory_written"] == 2
    # 禁用状态写回 skill.json，且发生在安装之后
    assert json.loads(texts[f"{ws}/skill.json"])["skills"]["beta"]["enabled"] is False
    assert order == ["install", "disable"]


@pytest.mark.asyncio
async def test_apply_bundle_installs_existing_without_create(monkeypatch):
    content = _make_bundle()

    class FakeFS:
        async def write_binary(self, path, data): pass
        async def read_text(self, path): return None
    @asynccontextmanager
    async def fake_remote_fs(instance, db):
        yield FakeFS()
    monkeypatch.setattr(svc, "remote_fs", fake_remote_fs)

    from app.services import skill_service
    created, installed = [], []
    async def fake_get_skill_by_slug(db, slug):
        return types.SimpleNamespace(id="g", slug=slug)  # exists
    async def fake_create_skill(db, req, user_id=None):
        created.append(req.slug); return {"slug": req.slug}
    async def fake_install_skill(db, instance_id, skill_slug):
        installed.append(skill_slug); return {}
    monkeypatch.setattr(skill_service, "get_skill_by_slug", fake_get_skill_by_slug)
    monkeypatch.setattr(skill_service, "create_skill", fake_create_skill)
    monkeypatch.setattr(skill_service, "install_skill", fake_install_skill)

    instance = types.SimpleNamespace(
        id="i1", runtime="openclaw",
        agent_display_name=None, agent_label=None, agent_description=None,
        agent_style=None, agent_theme_color=None, agent_avatar_url=None,
    )
    class FakeDB:
        async def commit(self): pass
    report = await svc.apply_bundle_to_instance(instance, FakeDB(), content, user_id="u1")
    assert created == []
    assert installed == ["alpha-skill"]
    assert report["skills"]["installed"] == ["alpha-skill"]
