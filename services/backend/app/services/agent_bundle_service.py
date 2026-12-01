"""Agent migration bundle — export side.

Collects an agent's deployed skill files + whitelisted memory files from the
instance filesystem and assembles them, together with persona/skill metadata,
into a single ``.dca`` (zip) byte stream.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import zipfile
from datetime import datetime, timezone
from typing import Any, Protocol

from app.core.exceptions import BadRequestError
from app.schemas.skill import SkillCreateRequest
from app.services.nfs_mount import remote_fs  # module-level for test monkeypatch
from app.services.runtime.skill_install_adapter import skill_state_adapter_for

logger = logging.getLogger(__name__)

FORMAT_VERSION = 1
BUNDLE_MANIFEST_NAME = "manifest.json"
SUPPORTED_FORMAT_VERSIONS = frozenset({1})


class FSProxy(Protocol):
    async def list_dir(self, path: str) -> list[dict] | None: ...
    async def read_binary(self, path: str) -> bytes | None: ...
    async def read_text(self, path: str) -> str | None: ...


async def _walk_files(
    fs: FSProxy,
    abs_dir: str,
    rel_prefix: str,
    out: dict[str, bytes],
    max_file_bytes: int | None = None,
) -> None:
    """Recursively read every file under ``abs_dir`` into ``out`` keyed by
    ``<rel_prefix>/<sub-path>``. When ``max_file_bytes`` is set, files whose
    listing ``size`` exceeds it are skipped BEFORE being read."""
    listing = await fs.list_dir(abs_dir)
    if not listing:
        return
    for item in listing:
        name = item["name"]
        child_abs = f"{abs_dir}/{name}"
        child_rel = f"{rel_prefix}/{name}" if rel_prefix else name
        if item["is_dir"]:
            await _walk_files(fs, child_abs, child_rel, out, max_file_bytes)
        else:
            if max_file_bytes is not None and item["size"] > max_file_bytes:
                continue
            data = await fs.read_binary(child_abs)
            if data is not None:
                out[child_rel] = data


async def collect_skill_entries(fs: FSProxy, skills_dir: str) -> dict[str, bytes]:
    """Return ``{"<skill_name>/<rel>": bytes}`` for every file under every skill
    directory. Empty dict when the skills dir does not exist."""
    out: dict[str, bytes] = {}
    listing = await fs.list_dir(skills_dir)
    if not listing:
        return out
    for item in listing:
        if not item["is_dir"]:
            continue
        skill_name = item["name"]
        await _walk_files(fs, f"{skills_dir}/{skill_name}", skill_name, out)
    return out


MEMORY_ROOT_SUFFIXES = (".md", ".txt")
# ``memory`` 为 openclaw / qwenpaw 共有的长期记忆目录；``digest`` 是 qwenpaw
# ReMe auto_dream 产出的高层记忆与兴趣主题，其他引擎没有该目录（跳过即可）。
MEMORY_SUBDIRS = ("memory", "digest")
BLOCKED_MEMORY_SEGMENTS = frozenset({
    "skills", "node_modules", ".git", "credentials", "temp", "logs", ".cache",
})
MAX_MEMORY_FILE_BYTES = 1_048_576          # 1 MB per file
MAX_MEMORY_TOTAL_BYTES = 16_777_216        # 16 MB total


async def collect_memory_entries(fs: FSProxy, home_root: str) -> dict[str, bytes]:
    """Return ``{"<home-relative path>": bytes}`` for whitelisted memory/persona
    files: top-level .md/.txt + the memory/ subtree. Excludes skills/, config,
    caches, oversized files; capped at MAX_MEMORY_TOTAL_BYTES total."""
    # Phase 1: collect all whitelisted candidate files (per-file cap already
    # applied — top-level via listing size, memory/ subtree via _walk_files).
    candidates: dict[str, bytes] = {}
    listing = await fs.list_dir(home_root) or []
    for item in listing:
        name = item["name"]
        if name in BLOCKED_MEMORY_SEGMENTS:
            continue
        if item["is_dir"]:
            if name in MEMORY_SUBDIRS:
                await _walk_files(
                    fs, f"{home_root}/{name}", name, candidates,
                    max_file_bytes=MAX_MEMORY_FILE_BYTES,
                )
        else:
            if not name.endswith(MEMORY_ROOT_SUFFIXES):
                continue
            if item["size"] > MAX_MEMORY_FILE_BYTES:
                continue
            data = await fs.read_binary(f"{home_root}/{name}")
            if data is None:
                continue
            candidates[name] = data

    # Phase 2: apply the total cap deterministically. Iterate candidates in
    # sorted path order; skip (continue) any file that would overflow the budget
    # so smaller later-sorting files can still fit. Result is independent of
    # list_dir traversal order.
    out: dict[str, bytes] = {}
    total = 0
    for rel in sorted(candidates):
        data = candidates[rel]
        if total + len(data) > MAX_MEMORY_TOTAL_BYTES:
            continue
        out[rel] = data
        total += len(data)
    return out


def _skill_names(skill_entries: dict[str, bytes]) -> dict[str, int]:
    """Map skill_name -> file_count from flat "<skill_name>/<rel>" keys."""
    counts: dict[str, int] = {}
    for key in skill_entries:
        skill_name = key.split("/", 1)[0]
        counts[skill_name] = counts.get(skill_name, 0) + 1
    return counts


def _build_skill_metadata(
    skill_entries: dict[str, bytes], skills: list[dict[str, Any]], disabled: list[str],
) -> list[dict[str, Any]]:
    by_name: dict[str, dict] = {}
    for g in skills:
        skill = g.get("skill") or {}
        name = skill.get("name")
        if name:
            by_name[name] = skill
    disabled_set = set(disabled or [])
    skills_meta: list[dict[str, Any]] = []
    for skill_name, file_count in sorted(_skill_names(skill_entries).items()):
        skill = by_name.get(skill_name, {})
        skills_meta.append({
            "skill_name": skill_name,
            "slug": skill.get("slug", skill_name),
            "name": skill.get("name", skill_name),
            "version": skill.get("version"),
            "source": skill.get("source", "emerged"),
            "category": skill.get("category"),
            "enabled": skill_name not in disabled_set,
            "file_count": file_count,
        })
    return skills_meta


def build_manifest(
    *, agent: dict[str, Any], skills: list[dict[str, Any]],
    skill_entries: dict[str, bytes], memory_entries: dict[str, bytes],
    disabled: list[str], source: dict[str, Any],
) -> dict[str, Any]:
    return {
        "format_version": FORMAT_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "source": source,
        "agent": agent,
        "skills": _build_skill_metadata(skill_entries, skills, disabled),
        "skills_config": {"disabled": sorted(set(disabled or []))},
        "memory": [
            {"path": path, "bytes": len(data)}
            for path, data in sorted(memory_entries.items())
        ],
    }


def build_export_bundle(
    *, agent: dict[str, Any], skills: list[dict[str, Any]],
    skill_entries: dict[str, bytes], memory_entries: dict[str, bytes],
    disabled: list[str], source: dict[str, Any],
) -> bytes:
    manifest = build_manifest(
        agent=agent, skills=skills, skill_entries=skill_entries,
        memory_entries=memory_entries, disabled=disabled, source=source,
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for rel, data in skill_entries.items():
            zf.writestr(f"skills/{rel}", data)
        for rel, data in memory_entries.items():
            zf.writestr(f"memory/{rel}", data)
    return buf.getvalue()


def _workspace_root_for(runtime: str, agent_key: str | None = None) -> str:
    """智能体工作区目录：人设 md 与长期记忆都相对它存放。

    openclaw/hermes 即数据根目录，qwenpaw 是 ``.qwenpaw/workspaces/<agent_key>``。
    """
    from app.services.runtime.registries.runtime_registry import (
        agent_workspace_rel_for,
    )
    return agent_workspace_rel_for(runtime, agent_key)


def _skills_dir_for(runtime: str, agent_key: str | None = None) -> str:
    from app.services.runtime.registries.runtime_registry import skills_dir_rel_for
    return skills_dir_rel_for(runtime, agent_key)


async def export_instance_bundle(
    instance: Any, db: Any, skills: list[dict[str, Any]], edition: str,
) -> bytes:
    runtime = getattr(instance, "runtime", "openclaw")
    agent_key = getattr(instance, "agent_key", None)
    workspace_root = _workspace_root_for(runtime, agent_key)
    skills_dir = _skills_dir_for(runtime, agent_key)
    adapter = skill_state_adapter_for(runtime, agent_key)

    async with remote_fs(instance, db) as fs:
        skill_entries = await collect_skill_entries(fs, skills_dir)
        memory_entries = await collect_memory_entries(fs, workspace_root)
        disabled = await adapter.read_disabled_skills(fs)

    agent = {
        "display_name": instance.agent_display_name,
        "label": instance.agent_label,
        "description": instance.agent_description,
        "style": instance.agent_style,
        "theme_color": instance.agent_theme_color,
        "avatar_url": instance.agent_avatar_url,
    }
    source = {"edition": edition, "instance_id": instance.id, "runtime": runtime}
    return build_export_bundle(
        agent=agent, skills=skills, skill_entries=skill_entries,
        memory_entries=memory_entries, disabled=disabled, source=source,
    )


# ── Import side ──────────────────────────────────


def _bytes_to_skill_file(rel_path: str, data: bytes) -> dict[str, Any]:
    """Convert raw bytes to a create_skill skill-file entry (utf-8 or base64)."""
    try:
        return {"path": rel_path, "content": data.decode("utf-8")}
    except UnicodeDecodeError:
        return {"path": rel_path, "content": base64.b64encode(data).decode("ascii"),
                "encoding": "base64"}


def parse_bundle(content: bytes) -> dict[str, Any]:
    """Open a .dca bundle and return {manifest, skill_files_by_name, memory}.

    - skill_files_by_name: {"<skill_name>": [{path, content, encoding?}]} (create_skill ready)
    - memory: {"<home-relative path>": bytes}
    Raises BadRequestError on invalid zip / missing manifest / unsupported version.
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        raise BadRequestError("无效的迁移包文件",
                              message_key="errors.agent_bundle.invalid_zip")
    with zf:
        names = set(zf.namelist())
        if BUNDLE_MANIFEST_NAME not in names:
            raise BadRequestError("迁移包缺少 manifest.json",
                                  message_key="errors.agent_bundle.missing_manifest")
        try:
            manifest = json.loads(zf.read(BUNDLE_MANIFEST_NAME).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise BadRequestError("迁移包 manifest 解析失败",
                                  message_key="errors.agent_bundle.bad_manifest")
        version = manifest.get("format_version") if isinstance(manifest, dict) else None
        if version not in SUPPORTED_FORMAT_VERSIONS:
            raise BadRequestError(
                f"不支持的迁移包版本: {version}",
                message_key="errors.agent_bundle.unsupported_version",
            )

        skill_files_by_name: dict[str, list[dict]] = {}
        memory: dict[str, bytes] = {}
        for name in zf.namelist():
            if name.endswith("/"):
                continue
            if name.startswith("skills/"):
                rest = name[len("skills/"):]
                head = rest.split("/", 1)
                if len(head) != 2:
                    continue
                skill_name, rel = head
                skill_files_by_name.setdefault(skill_name, []).append(
                    _bytes_to_skill_file(rel, zf.read(name))
                )
            elif name.startswith("memory/"):
                rel = name[len("memory/"):]
                if rel:
                    memory[rel] = zf.read(name)
    return {"manifest": manifest, "skill_files_by_name": skill_files_by_name, "memory": memory}


def bundle_summary(manifest: dict[str, Any]) -> dict[str, Any]:
    """Derive a UI-facing preview from the manifest (no file bytes)."""
    return {
        "format_version": manifest.get("format_version"),
        "agent": manifest.get("agent") or {},
        "skills": [
            {
                "skill_name": s.get("skill_name"),
                "slug": s.get("slug"),
                "name": s.get("name"),
                "enabled": s.get("enabled", True),
                "file_count": s.get("file_count", 0),
            }
            for s in (manifest.get("skills") or [])
        ],
        "memory": [
            {"path": m.get("path"), "bytes": m.get("bytes", 0)}
            for m in (manifest.get("memory") or [])
        ],
    }


# ── Apply orchestrator ───────────────────────────

_PERSONA_FIELDS = (
    ("display_name", "agent_display_name"),
    ("label", "agent_label"),
    ("description", "agent_description"),
    ("style", "agent_style"),
    ("theme_color", "agent_theme_color"),
    ("avatar_url", "agent_avatar_url"),
)


def _apply_persona(instance: Any, agent: dict[str, Any]) -> bool:
    applied = False
    for src_key, attr in _PERSONA_FIELDS:
        if src_key in agent and agent[src_key] is not None:
            setattr(instance, attr, agent[src_key])
            applied = True
    return applied


def _skill_meta_by_name(manifest: dict[str, Any]) -> dict[str, dict]:
    return {s.get("skill_name"): s for s in (manifest.get("skills") or []) if s.get("skill_name")}


async def apply_bundle_to_instance(
    instance: Any, db: Any, content: bytes, user_id: str | None,
) -> dict[str, Any]:
    from app.services import skill_service

    parsed = parse_bundle(content)
    manifest = parsed["manifest"]
    runtime = getattr(instance, "runtime", "openclaw")
    agent_key = getattr(instance, "agent_key", None)
    workspace_root = _workspace_root_for(runtime, agent_key)
    adapter = skill_state_adapter_for(runtime, agent_key)

    persona_applied = _apply_persona(instance, manifest.get("agent") or {})
    if persona_applied:
        # 人设是能力画像的输入，改了就得让分诊链路重算
        from app.services.triage import capability_profile
        await capability_profile.mark_stale(db, instance.id)
    await db.commit()

    memory_written = 0
    disabled = (manifest.get("skills_config") or {}).get("disabled") or []
    async with remote_fs(instance, db) as fs:
        for rel, data in parsed["memory"].items():
            await fs.write_binary(f"{workspace_root}/{rel}", data)
            memory_written += 1

    skill_meta = _skill_meta_by_name(manifest)
    installed: list[str] = []
    created: list[str] = []
    skipped: list[str] = []
    for skill_name, files in parsed["skill_files_by_name"].items():
        meta = skill_meta.get(skill_name, {})
        slug = meta.get("slug") or skill_name
        try:
            existing = await skill_service.get_skill_by_slug(db, slug)
            if existing is None:
                req = SkillCreateRequest(
                    name=meta.get("name") or skill_name,
                    slug=slug,
                    description=f"导入迁移技能：{meta.get('name') or skill_name}",
                    short_description=None,
                    category=meta.get("category"),
                    source="manual",
                    version=meta.get("version") or "1.0.0",
                    is_published=False,
                    manifest={"skill": {"name": skill_name, "files": files}},
                    tags=["imported"],
                )
                await skill_service.create_skill(db, req, user_id=user_id)
                created.append(slug)
            await skill_service.install_skill(db, instance.id, slug)
            installed.append(slug)
        except Exception as exc:  # noqa: BLE001 — best-effort per skill, report and continue
            logger.warning("导入技能失败 skill=%s slug=%s err=%s", skill_name, slug, exc)
            skipped.append(slug)

    # 安装技能会把它在引擎清单里置为启用（qwenpaw 的 skill.json 尤其如此），
    # 因此禁用状态必须在全部安装完成之后再回放。
    if disabled:
        async with remote_fs(instance, db) as fs:
            try:
                await adapter.set_disabled_skills(fs, disabled)
            except ValueError as exc:  # 配置损坏不该让整包导入失败
                logger.warning("回放技能禁用状态失败 runtime=%s err=%s", runtime, exc)

    return {
        "persona_applied": persona_applied,
        "memory_written": memory_written,
        "skills": {"installed": installed, "created": created, "skipped": skipped},
    }
