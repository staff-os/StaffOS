import io as _io
import json as _json
import types
import zipfile as _zip
from contextlib import asynccontextmanager

import pytest

from app.services import agent_bundle_service as svc


class FakeFS:
    """In-memory FS proxy mimicking PodFS/DockerFS for the methods the bundle
    service uses. Keys are home-relative paths (no leading /root)."""
    def __init__(self, files: dict[str, bytes]):
        # files: {"path/to/file": b"..."}
        self._files = dict(files)

    def _children(self, dir_path: str):
        prefix = dir_path.rstrip("/") + "/"
        seen: dict[str, bool] = {}
        for p in self._files:
            if not p.startswith(prefix):
                continue
            rest = p[len(prefix):]
            head = rest.split("/", 1)
            name = head[0]
            is_dir = len(head) > 1
            # last writer wins; a name that is ever a dir stays a dir
            seen[name] = seen.get(name, False) or is_dir
        return seen

    async def list_dir(self, path: str):
        path = path.rstrip("/")
        children = self._children(path)
        # path is "not found" only if no files live under it AND it is not a known file
        if not children and not any(p == path for p in self._files):
            return None
        items = []
        for name, is_dir in children.items():
            full = f"{path}/{name}"
            size = 0 if is_dir else len(self._files.get(full, b""))
            items.append({"name": name, "is_dir": is_dir, "size": size, "modified_at": 0.0})
        items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
        return items

    async def read_binary(self, path: str):
        return self._files.get(path.rstrip("/"))

    async def read_text(self, path: str):
        data = self._files.get(path.rstrip("/"))
        return data.decode("utf-8") if data is not None else None


@pytest.mark.asyncio
async def test_collect_skill_entries_walks_all_files():
    fs = FakeFS({
        ".openclaw/skills/alpha/SKILL.md": b"# Alpha",
        ".openclaw/skills/alpha/scripts/run.py": b"print(1)",
        ".openclaw/skills/beta/SKILL.md": b"# Beta",
    })
    entries = await svc.collect_skill_entries(fs, ".openclaw/skills")
    assert entries == {
        "alpha/SKILL.md": b"# Alpha",
        "alpha/scripts/run.py": b"print(1)",
        "beta/SKILL.md": b"# Beta",
    }


@pytest.mark.asyncio
async def test_collect_skill_entries_empty_when_no_skills_dir():
    fs = FakeFS({".openclaw/openclaw.json": b"{}"})
    assert await svc.collect_skill_entries(fs, ".openclaw/skills") == {}


@pytest.mark.asyncio
async def test_collect_memory_entries_whitelist():
    fs = FakeFS({
        ".openclaw/AGENTS.md": b"persona",
        ".openclaw/MEMORY.md": b"mem",
        ".openclaw/openclaw.json": b"{}",                 # excluded (not .md/.txt)
        ".openclaw/memory/notes.md": b"note",             # included (memory/ subtree)
        ".openclaw/memory/log/big.md": b"x" * 10,         # included
        ".openclaw/skills/alpha/SKILL.md": b"# Alpha",    # excluded (skills dir)
        ".openclaw/node_modules/pkg/index.js": b"x",      # excluded (blocked)
    })
    entries = await svc.collect_memory_entries(fs, ".openclaw")
    assert entries == {
        "AGENTS.md": b"persona",
        "MEMORY.md": b"mem",
        "memory/notes.md": b"note",
        "memory/log/big.md": b"x" * 10,
    }


@pytest.mark.asyncio
async def test_collect_memory_entries_skips_oversized(monkeypatch):
    monkeypatch.setattr(svc, "MAX_MEMORY_FILE_BYTES", 4)
    fs = FakeFS({
        ".openclaw/AGENTS.md": b"ok",          # 2 bytes, kept
        ".openclaw/HUGE.md": b"toolongnow",     # 10 bytes, skipped
    })
    entries = await svc.collect_memory_entries(fs, ".openclaw")
    assert entries == {"AGENTS.md": b"ok"}


@pytest.mark.asyncio
async def test_collect_memory_entries_total_cap_is_deterministic_and_keeps_small_files(monkeypatch):
    # Budget admits the small file but not the big one (which sorts FIRST).
    monkeypatch.setattr(svc, "MAX_MEMORY_TOTAL_BYTES", 5)
    # "memory/aaa_big.md" sorts BEFORE "memory/zzz_small.md" but would exhaust
    # the total budget. With an early `return` it would abort on the big file
    # and the small, later-sorting file would be lost. With `continue` the big
    # one is skipped while the small one still fits — deterministic regardless
    # of list_dir traversal order.
    fs = FakeFS({
        ".openclaw/memory/aaa_big.md": b"x" * 8,    # within per-file cap, 8 > 5 budget -> skipped
        ".openclaw/memory/zzz_small.md": b"y" * 3,  # 3 <= 5 -> must survive
    })
    entries = await svc.collect_memory_entries(fs, ".openclaw")
    assert entries == {"memory/zzz_small.md": b"y" * 3}


class RaisingFakeFS(FakeFS):
    """FakeFS variant that raises if read_binary is called on a forbidden path,
    proving the caller skipped it pre-read."""
    def __init__(self, files, no_read_paths):
        super().__init__(files)
        self._no_read = set(no_read_paths)

    async def read_binary(self, path):
        if path.rstrip("/") in self._no_read:
            raise AssertionError(f"read_binary should not be called on {path}")
        return await super().read_binary(path)


@pytest.mark.asyncio
async def test_walk_files_skips_oversized_before_read(monkeypatch):
    monkeypatch.setattr(svc, "MAX_MEMORY_FILE_BYTES", 4)
    fs = RaisingFakeFS(
        {
            ".openclaw/memory/ok.md": b"ok",            # 2 bytes, kept
            ".openclaw/memory/huge.md": b"toolongnow",  # 10 bytes, must NOT be read
        },
        no_read_paths={".openclaw/memory/huge.md"},
    )
    entries = await svc.collect_memory_entries(fs, ".openclaw")
    assert entries == {"memory/ok.md": b"ok"}


def _agent():
    return {
        "display_name": "小安", "label": "安全分析师", "description": "desc",
        "style": "calm", "theme_color": "#3366ff", "avatar_url": None,
    }


def test_build_export_bundle_structure_and_manifest():
    skill_entries = {"alpha/SKILL.md": b"# Alpha", "alpha/scripts/run.py": b"print(1)"}
    memory_entries = {"AGENTS.md": b"persona"}
    skills = [{"status": "installed", "installed_version": "1.0.0",
              "skill": {"slug": "alpha-skill", "name": "alpha", "version": "1.0.0",
                       "source": "official", "category": "tools"}}]
    data = svc.build_export_bundle(
        agent=_agent(), skills=skills, skill_entries=skill_entries,
        memory_entries=memory_entries, disabled=["beta"],
        source={"edition": "ce", "instance_id": "i1", "runtime": "openclaw"},
    )
    zf = _zip.ZipFile(_io.BytesIO(data))
    names = set(zf.namelist())
    assert "manifest.json" in names
    assert "skills/alpha/SKILL.md" in names
    assert "skills/alpha/scripts/run.py" in names
    assert "memory/AGENTS.md" in names

    manifest = _json.loads(zf.read("manifest.json"))
    assert manifest["format_version"] == 1
    assert manifest["agent"]["display_name"] == "小安"
    assert manifest["source"]["instance_id"] == "i1"
    # skill "alpha" present on FS -> metadata merged from skills (matched by name)
    alpha = next(s for s in manifest["skills"] if s["skill_name"] == "alpha")
    assert alpha["slug"] == "alpha-skill"
    assert alpha["version"] == "1.0.0"
    assert alpha["source"] == "official"
    assert alpha["enabled"] is True          # "alpha" not in disabled
    assert alpha["file_count"] == 2
    assert {"path": "AGENTS.md", "bytes": 7} in manifest["memory"]


@pytest.mark.asyncio
async def test_export_instance_bundle_orchestrates(monkeypatch):
    fs = FakeFS({
        ".openclaw/openclaw.json": b'{"skills":{"entries":{"beta":{"enabled":false}}}}',
        ".openclaw/skills/alpha/SKILL.md": b"# Alpha",
        ".openclaw/AGENTS.md": b"persona",
    })

    @asynccontextmanager
    async def fake_remote_fs(instance, db):
        yield fs

    monkeypatch.setattr(svc, "remote_fs", fake_remote_fs)

    instance = types.SimpleNamespace(
        id="i1", runtime="openclaw",
        agent_display_name="小安", agent_label="安全分析师",
        agent_description="desc", agent_style="calm",
        agent_theme_color="#3366ff", agent_avatar_url=None,
    )
    skills = [{"skill": {"slug": "alpha-skill", "name": "alpha", "version": "1.0.0",
                       "source": "official", "category": "tools"}}]

    data = await svc.export_instance_bundle(instance, db=None, skills=skills, edition="ce")

    import io
    import json
    import zipfile
    zf = zipfile.ZipFile(io.BytesIO(data))
    manifest = json.loads(zf.read("manifest.json"))
    assert manifest["agent"]["display_name"] == "小安"
    assert manifest["source"] == {"edition": "ce", "instance_id": "i1", "runtime": "openclaw"}
    assert "skills/alpha/SKILL.md" in zf.namelist()
    assert "memory/AGENTS.md" in zf.namelist()
    assert manifest["skills_config"]["disabled"] == ["beta"]


@pytest.mark.asyncio
async def test_export_instance_bundle_qwenpaw_workspace_layout(monkeypatch):
    """qwenpaw 的人设/记忆都在 .qwenpaw/workspaces/default 下，启停状态在 skill.json。"""
    ws = ".qwenpaw/workspaces/default"
    fs = FakeFS({
        f"{ws}/AGENTS.md": b"persona",
        f"{ws}/SOUL.md": b"soul",
        f"{ws}/PROFILE.md": b"profile",
        f"{ws}/MEMORY.md": b"long-term",
        f"{ws}/memory/2026-06-29/project-plan.md": b"plan",
        f"{ws}/digest/interests.yaml": b"topics: []",
        f"{ws}/skills/alpha/SKILL.md": b"# Alpha",
        f"{ws}/skill.json": (
            b'{"skills":{"alpha":{"enabled":true},"beta":{"enabled":false}}}'
        ),
        # 会话/浏览器数据不属于可迁移内容
        f"{ws}/chats.json": b"{}",
        f"{ws}/agent.json": b"{}",
        f"{ws}/browser/cookies.db": b"binary",
        ".qwenpaw/config.json": b"{}",
    })

    @asynccontextmanager
    async def fake_remote_fs(instance, db):
        yield fs

    monkeypatch.setattr(svc, "remote_fs", fake_remote_fs)

    instance = types.SimpleNamespace(
        id="i1", runtime="qwenpaw",
        agent_display_name="小安", agent_label="安全分析师",
        agent_description="desc", agent_style="calm",
        agent_theme_color="#3366ff", agent_avatar_url=None,
    )

    data = await svc.export_instance_bundle(instance, db=None, skills=[], edition="ce")

    zf = _zip.ZipFile(_io.BytesIO(data))
    names = set(zf.namelist())
    assert "memory/AGENTS.md" in names
    assert "memory/SOUL.md" in names
    assert "memory/PROFILE.md" in names
    assert "memory/MEMORY.md" in names
    assert "memory/memory/2026-06-29/project-plan.md" in names
    assert "memory/digest/interests.yaml" in names
    assert "skills/alpha/SKILL.md" in names
    assert not any(n.startswith("memory/browser/") for n in names)
    assert "memory/chats.json" not in names
    assert "memory/agent.json" not in names

    manifest = _json.loads(zf.read("manifest.json"))
    assert manifest["skills_config"]["disabled"] == ["beta"]
