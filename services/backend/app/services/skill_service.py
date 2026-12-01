"""技能管理、安装与学习服务。"""

import asyncio
import hashlib
import hmac
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Coroutine
from urllib.parse import urlencode

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_staffos_webhook_base_url, settings
from app.core.exceptions import AppException, BadRequestError, ConflictError, NotFoundError
from app.models.base import not_deleted
from app.models.instance import Instance, InstanceStatus
from app.models.skill import (
    InstanceSkill,
    InstanceSkillStatus,
    Skill,
    SkillReviewStatus,
    SkillSource,
)
from app.models.workspace_agent import WorkspaceAgent
from app.schemas.skill import (
    CoInstallPair,
    LearningCallbackPayload,
    SkillCreateRequest,
    SkillStatsResponse,
    TagStats,
    UpdateSkillRequest,
)
from app.services.nfs_mount import RemoteFS, SkillScanError, remote_fs
from app.services.registry_aggregator import get_aggregator
from app.services.runtime.skill_install_adapter import SkillInstallAdapter

logger = logging.getLogger(__name__)

# 内置技能源目录，与 _deploy_skill_scripts 取 skill_scripts 的方式一致
_BUILTIN_SKILLS_DIR = Path(__file__).resolve().parent.parent / "data" / "builtin_skills"


def _get_skill_install_adapter(
    runtime: str, agent_key: str | None = None,
) -> SkillInstallAdapter:
    """Get the SkillInstallAdapter for a given runtime, falling back to NoopSkillInstallAdapter.

    ``agent_key`` scopes the adapter to one agent's workspace on multi-agent
    runtimes (qwenpaw); single-agent runtimes ignore it.
    """
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY

    spec = RUNTIME_REGISTRY.get(runtime)
    if spec and spec.skill_install_adapter:
        return spec.skill_install_adapter.for_agent(agent_key)
    from app.services.runtime.noop_skill_install_adapter import NoopSkillInstallAdapter
    return NoopSkillInstallAdapter()


async def _deploy_skill_from_manifest(
    fs: RemoteFS,
    skill: dict,
    adapter: SkillInstallAdapter,
    fallback_name: str,
    fallback_desc: str = "",
) -> str:
    """Deploy skill files from manifest, supporting both new (files) and old (content) formats.

    Returns the skill name.
    """
    skill_name = skill.get("name", fallback_name)

    # 内置技能的权威副本是后端磁盘上的目录，整目录原样拷贝，DB 不存文件内容。
    source_dir = skill.get("source_dir")
    if source_dir:
        local_dir = _BUILTIN_SKILLS_DIR / source_dir
        if local_dir.is_dir():
            await adapter.deploy_skill_dir(fs, skill_name, local_dir)
            return skill_name
        # 外部 registry 同步来的同 slug 技能会带上本地不存在的 source_dir，回退 manifest。
        logger.warning("内置技能目录不存在，回退 manifest 下发: %s", local_dir)

    files = skill.get("files", [])
    if files:
        await adapter.deploy_skill_files(fs, skill_name, files)
    else:
        content = skill.get("content", "")
        await adapter.deploy_skill(fs, skill_name, content, fallback_desc)
    return skill_name


async def _get_instance_workspace_ids(db: AsyncSession, instance_id: str) -> list[str]:
    """Get all workspace IDs for an instance."""
    result = await db.execute(
        select(WorkspaceAgent.workspace_id).where(
            WorkspaceAgent.instance_id == instance_id,
            WorkspaceAgent.deleted_at.is_(None),
        )
    )
    return [row[0] for row in result.all()]


_background_tasks: set[asyncio.Task] = set()


def _fire_task(coro: Coroutine) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


@asynccontextmanager
async def _instance_pg_advisory_lock(instance_id: str):
    """PostgreSQL advisory lock scoped to an instance, for serializing NFS operations.

    Uses session-level pg_advisory_lock/pg_advisory_unlock on a dedicated connection
    so the lock is held across the entire async block regardless of transaction boundaries.
    """
    from app.core.deps import async_session_factory

    lock_key = hash(instance_id) % (2**31)
    async with async_session_factory() as lock_db:
        await lock_db.execute(text("SELECT pg_advisory_lock(:key)"), {"key": lock_key})
        try:
            yield
        finally:
            await lock_db.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key})


def _json_loads(raw: str | None) -> list | dict | None:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None


def _json_dumps(obj) -> str | None:
    if obj is None:
        return None
    return json.dumps(obj, ensure_ascii=False)


def _gene_callback_secret() -> str:
    return settings.SKILL_CALLBACK_SECRET or settings.JWT_SECRET


def sign_skill_callback(task_id: str, instance_id: str, mode: str) -> str:
    payload = f"{task_id}:{instance_id}:{mode}"
    return hmac.new(
        _gene_callback_secret().encode(),
        payload.encode(),
        hashlib.sha256,
    ).hexdigest()


def verify_skill_callback_signature(payload: LearningCallbackPayload, mode: str, sig: str) -> bool:
    expected = sign_skill_callback(payload.task_id, payload.instance_id, mode)
    return hmac.compare_digest(expected, sig)


def build_skill_callback_url(base_url: str, path: str, task_id: str, instance_id: str, mode: str) -> str:
    params = urlencode({
        "instance_id": instance_id,
        "sig": sign_skill_callback(task_id, instance_id, mode),
    })
    return f"{base_url}{path}?{params}"


def _truncate_text(text: str, limit: int = 120) -> str:
    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized
    return normalized[: limit - 3].rstrip() + "..."


def _build_skill_summary(gene_obj: Skill) -> str:
    raw = (gene_obj.short_description or gene_obj.description or "").strip()
    if not raw:
        return ""
    return _truncate_text(raw)


async def _notify_skill_learned_in_workspace(
    db: AsyncSession,
    *,
    instance: Instance,
    gene_obj: Skill,
    workspace_id: str | None,
) -> None:
    if not workspace_id:
        return

    try:
        from sqlalchemy import select as sa_select

        from app.api.workspaces import broadcast_event
        from app.services.collaboration_service import send_system_message_to_agents
        agents_q = await db.execute(
            sa_select(Instance.id)
            .join(
                WorkspaceAgent,
                (WorkspaceAgent.instance_id == Instance.id)
                & (WorkspaceAgent.deleted_at.is_(None)),
            )
            .where(
                WorkspaceAgent.workspace_id == workspace_id,
                Instance.status == "running",
                Instance.deleted_at.is_(None),
                Instance.id != instance.id,
            )
        )
        agent_ids = [r[0] for r in agents_q.all()]

        audience_user_ids: list[str] = []

        if not agent_ids:
            return

        agent_name = instance.agent_display_name or instance.name
        summary = _build_skill_summary(gene_obj)
        skill_label = f"{gene_obj.name}（{gene_obj.slug}）"

        agent_message = f"系统通知：{agent_name} 刚学会了 {skill_label}。"
        if summary:
            agent_message += f" 主要用于：{summary}。"
        agent_message += " 仅同步技能变化，无需回复；如无补充请回复 NO_REPLY。"

        # 人类侧的技能学习通知统一走
        # 下面的 broadcast_event，不再逐个 human 节点投递。
        if agent_ids:
            try:
                await send_system_message_to_agents(
                    workspace_id,
                    agent_ids,
                    agent_message,
                    db,
                )
            except Exception as exc:
                logger.warning(
                    "技能学习通知 agents 失败 workspace=%s instance=%s err=%s",
                    workspace_id,
                    instance.id,
                    exc,
                )

        if audience_user_ids:
            broadcast_event(workspace_id, "agent:skill_learned", {
                "instance_id": instance.id,
                "agent_name": agent_name,
                "skill_name": gene_obj.name,
                "skill_slug": gene_obj.slug,
                "summary": summary,
                "audience_user_ids": audience_user_ids,
            })
    except Exception as exc:
        logger.warning(
            "技能学习工作区通知失败 workspace=%s instance=%s skill=%s err=%s",
            workspace_id,
            instance.id,
            gene_obj.slug,
            exc,
        )


# 旧调用点保留空实现。


async def _record_evolution(
    db: AsyncSession,
    instance_id: str,
    event_type: str,
    skill_name: str,
    skill_slug: str | None = None,
    skill_id: str | None = None,
    genome_id: str | None = None,
    details: dict | None = None,
) -> None:
    """保留旧调用入口，无持久化操作。"""
    return


SKILL_PACKAGE_EXTENSIONS = (".zip", ".skill", ".tar", ".tar.gz", ".tgz")


def _normalize_skill_filename(filename: str | None) -> str:
    name = (filename or "").strip()
    for ext in SKILL_PACKAGE_EXTENSIONS:
        if name.endswith(ext):
            return name[: -len(ext)]
    return name


class _ArchiveEntry:
    """Normalized archive entry — filename and a callable that returns raw bytes."""

    __slots__ = ("filename", "_reader")

    def __init__(self, filename: str, reader):
        self.filename = filename
        self._reader = reader

    def read_bytes(self) -> bytes:
        return self._reader()


def _extract_zip_entries(content: bytes) -> list[_ArchiveEntry]:
    """Extract entries from a zip/.skill archive."""
    import io
    import zipfile

    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        raise BadRequestError(
            "无效的压缩包文件",
            message_key="errors.skill_package.invalid_zip",
        )

    with zf:
        bad_file = zf.testzip()
        if bad_file is not None:
            raise BadRequestError(
                f"压缩包损坏: {bad_file}",
                message_key="errors.skill_package.corrupt_zip",
            )
        # Capture reads before the zip file handle closes
        entries: list[_ArchiveEntry] = []
        cached: dict[str, bytes] = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            if info.filename.startswith("__MACOSX") or info.filename.startswith("."):
                continue
            cached[info.filename] = zf.read(info.filename)
            entries.append(_ArchiveEntry(info.filename, lambda fn=info.filename: cached[fn]))
        return entries


def _extract_tar_entries(content: bytes) -> list[_ArchiveEntry]:
    """Extract entries from a tar/tar.gz/tgz archive."""
    import io
    import tarfile

    try:
        tf = tarfile.open(fileobj=io.BytesIO(content), mode="r:*")
    except tarfile.TarError:
        raise BadRequestError(
            "无效的压缩包文件",
            message_key="errors.skill_package.invalid_zip",
        )

    with tf:
        entries: list[_ArchiveEntry] = []
        cached: dict[str, bytes] = {}
        for member in tf.getmembers():
            if not member.isfile():
                continue
            name = member.name
            if name.startswith("__MACOSX") or name.startswith("."):
                continue
            cached[name] = tf.extractfile(member).read()
            entries.append(_ArchiveEntry(name, lambda fn=name: cached[fn]))
        return entries


def parse_skill_package(content: bytes) -> dict:
    """Parse a .zip / .skill / .tar / .tar.gz skill package and validate against the SKILL spec.

    Returns a dict with keys: name, description, slug_suggestion, skill_files.
    Each entry in ``skill_files`` has ``path`` (normalized to skill root),
    ``content`` (utf-8 or base64), and optional ``encoding``.

    Raises :class:`BadRequestError` with i18n message keys for invalid packages.
    """
    import base64

    # Detect archive format and extract entries
    if _is_zip(content):
        entries = _extract_zip_entries(content)
    elif _is_tar(content):
        entries = _extract_tar_entries(content)
    else:
        raise BadRequestError(
            "无效的压缩包文件",
            message_key="errors.skill_package.invalid_zip",
        )

    if not entries:
        raise BadRequestError(
            "技能包为空或不包含有效文件",
            message_key="errors.skill_package.empty",
        )

    # Find SKILL.md (at root or in a single top-level subdirectory)
    skill_md_path: str | None = None
    prefix = ""
    for entry in entries:
        if entry.filename == "SKILL.md":
            skill_md_path = entry.filename
            prefix = ""
            break
    if skill_md_path is None:
        top_dirs = {
            entry.filename.split("/", 1)[0]
            for entry in entries
            if "/" in entry.filename
        }
        roots_without_dir = [
            entry for entry in entries if "/" not in entry.filename
        ]
        if len(top_dirs) == 1 and not roots_without_dir:
            only_dir = next(iter(top_dirs))
            candidate = f"{only_dir}/SKILL.md"
            if any(entry.filename == candidate for entry in entries):
                skill_md_path = candidate
                prefix = f"{only_dir}/"

    if skill_md_path is None:
        raise BadRequestError(
            "技能包必须包含 SKILL.md（位于根目录或唯一一级子目录）",
            message_key="errors.skill_package.missing_skill_md",
        )

    skill_md_entry = next(e for e in entries if e.filename == skill_md_path)
    try:
        skill_md_text = skill_md_entry.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise BadRequestError(
            "SKILL.md 必须为 UTF-8 编码",
            message_key="errors.skill_package.invalid_encoding",
        )

    if not _has_frontmatter(skill_md_text):
        raise BadRequestError(
            "SKILL.md 缺少 YAML frontmatter（首行需为 ---）",
            message_key="errors.skill_package.missing_frontmatter",
        )

    fm = _parse_skill_frontmatter(skill_md_text)
    name = str(fm.get("name") or "").strip()
    description = str(fm.get("description") or "").strip()
    if not name:
        raise BadRequestError(
            "SKILL.md frontmatter 缺少 name 字段",
            message_key="errors.skill_package.missing_name",
        )
    if not description:
        raise BadRequestError(
            "SKILL.md frontmatter 缺少 description 字段",
            message_key="errors.skill_package.missing_description",
        )

    skill_files: list[dict] = []
    for entry in entries:
        rel_path = entry.filename
        if prefix and rel_path.startswith(prefix):
            rel_path = rel_path[len(prefix):]
        if not rel_path:
            continue
        raw_bytes = entry.read_bytes()
        try:
            skill_files.append({
                "path": rel_path,
                "content": raw_bytes.decode("utf-8"),
            })
        except UnicodeDecodeError:
            skill_files.append({
                "path": rel_path,
                "content": base64.b64encode(raw_bytes).decode("ascii"),
                "encoding": "base64",
            })

    import re as _re
    slug_seed = _re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    slug_suggestion = slug_seed or "skill"

    return {
        "name": name,
        "description": description,
        "slug_suggestion": slug_suggestion,
        "skill_files": skill_files,
    }


def _is_zip(content: bytes) -> bool:
    """Detect whether *content* is a zip archive by its magic bytes."""
    return content[:4] == b"PK\x03\x04" or content[:4] == b"PK\x05\x06"


def _is_tar(content: bytes) -> bool:
    """Detect whether *content* is a tar archive (optionally gzip-compressed)."""
    # gzip magic bytes
    if content[:2] == b"\x1f\x8b":
        return True
    # tar magic bytes at offset 257
    if len(content) >= 265 and content[257:262] == b"ustar":
        return True
    return False


def _has_frontmatter(content: str) -> bool:
    """Check whether SKILL.md content begins with YAML front matter (``---``)."""
    return content.lstrip().startswith("---")


def _parse_skill_frontmatter(content: str) -> dict:
    """Extract YAML front matter from SKILL.md content as a dict."""
    import yaml

    stripped = content.lstrip()
    if not stripped.startswith("---"):
        return {}
    end = stripped.find("\n---", 3)
    if end == -1:
        return {}
    try:
        return yaml.safe_load(stripped[3:end]) or {}
    except Exception:
        return {}


def _skill_body(content: str) -> str:
    """Return the body of SKILL.md (everything after front matter)."""
    stripped = content.lstrip()
    if not stripped.startswith("---"):
        return content
    end = stripped.find("\n---", 3)
    if end == -1:
        return content
    return stripped[end + 4:].lstrip()


def _validate_skill_metadata(
    manifest: dict | None,
    short_description: str | None,
    description: str | None,
) -> None:
    """Reject skill creation when skill metadata is insufficient for runtime discovery.

    Most runtimes require YAML front matter (name + description) in SKILL.md.
    Either the skill content must already include front matter, or the skill
    must provide a description so the adapter can generate it during deployment.
    """
    if not manifest or "skill" not in manifest:
        return
    skill = manifest["skill"]
    content = skill.get("content", "")
    if _has_frontmatter(content):
        return
    if not (short_description or description):
        raise BadRequestError(
            "提供技能正文时，必须填写 short_description 或 description"
            "（OpenClaw 需要 YAML front matter 中的 description 字段来发现 skill）",
        )


def _skill_to_dict(skill: Skill) -> dict:
    return {
        "id": skill.id,
        "name": skill.name,
        "slug": skill.slug,
        "description": skill.description,
        "short_description": skill.short_description,
        "category": skill.category,
        "tags": _json_loads(skill.tags) or [],
        "source": skill.source,
        "source_ref": skill.source_ref,
        "icon": skill.icon,
        "version": skill.version,
        "manifest": _json_loads(skill.manifest),
        "dependencies": _json_loads(skill.dependencies) or [],
        "synergies": _json_loads(skill.synergies) or [],
        "parent_skill_id": skill.parent_skill_id,
        "created_by_instance_id": skill.created_by_instance_id,
        "install_count": skill.install_count,
        "avg_rating": skill.avg_rating,
        "effectiveness_score": 0.0,
        "is_featured": skill.is_featured,
        "review_status": skill.review_status,
        "is_published": skill.is_published,
        "created_by": skill.created_by,
        "visibility": getattr(skill, "visibility", "public"),
        "source_registry": getattr(skill, "source_registry", None),
        "created_at": skill.created_at,
        "updated_at": skill.updated_at,
    }


def _registry_item_to_dict(item) -> dict:
    """Convert a RegistrySkillItem to the dict format expected by frontends."""
    return {
        "id": item.local_id or item.slug,
        "name": item.name,
        "slug": item.slug,
        "description": item.description,
        "short_description": item.short_description,
        "category": item.category,
        "tags": item.tags or [],
        "source": item.source,
        "source_ref": item.source_ref,
        "icon": item.icon,
        "version": item.version or "",
        "manifest": item.manifest,
        "dependencies": item.dependencies or [],
        "synergies": item.synergies or [],
        "parent_skill_id": item.parent_skill_id,
        "created_by_instance_id": item.created_by_instance_id,
        "install_count": item.install_count,
        "avg_rating": item.avg_rating,
        "effectiveness_score": item.effectiveness_score,
        "is_featured": item.is_featured,
        "review_status": item.review_status,
        "is_published": item.is_published,
        "created_by": item.created_by,
        "visibility": item.visibility,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "source_registry": item.source_registry,
        "source_registry_name": item.source_registry_name,
    }


# ═══════════════════════════════════════════════════
#  CRUD + Market Query
# ═══════════════════════════════════════════════════


async def _list_skills_local(
    db: AsyncSession,
    *,
    keyword: str | None = None,
    tag: str | None = None,
    category: str | None = None,
    source: str | None = None,
    visibility: str | None = None,
    sort: str = "popularity",
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict], int]:
    base = select(Skill).where(not_deleted(Skill), Skill.is_published.is_(True))

    if visibility in ("org_private", "public"):
        base = base.where(Skill.visibility == visibility)

    if keyword:
        base = base.where(Skill.name.ilike(f"%{keyword}%") | Skill.slug.ilike(f"%{keyword}%"))
    if tag:
        base = base.where(Skill.tags.ilike(f'%"{tag}"%'))
    if category:
        base = base.where(Skill.category == category)
    if source:
        base = base.where(Skill.source == source)

    count_q = select(func.count()).select_from(base.subquery())
    total = (await db.execute(count_q)).scalar() or 0

    sort_map = {
        "popularity": Skill.install_count.desc(),
        "rating": Skill.avg_rating.desc(),
        "newest": Skill.created_at.desc(),
    }
    base = base.order_by(sort_map.get(sort, Skill.install_count.desc()))
    base = base.offset((page - 1) * page_size).limit(page_size)

    result = await db.execute(base)
    skills = result.scalars().all()
    return [_skill_to_dict(g) for g in skills], total


async def list_skills(
    db: AsyncSession,
    *,
    keyword: str | None = None,
    tag: str | None = None,
    category: str | None = None,
    source: str | None = None,
    visibility: str | None = None,
    sort: str = "popularity",
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict], int]:
    aggregator = get_aggregator()
    result = await aggregator.search(
        keyword=keyword, tag=tag, category=category, source=source,
        visibility=visibility,
        sort=sort, page=page, page_size=page_size,
    )
    items = [_registry_item_to_dict(item) for item in result.items]
    return items, result.total


async def _backfill_local_manifest(db: AsyncSession, slug: str) -> dict | None:
    """为来自外部 registry 的本地缓存 skill 回填缺失的 manifest。

    聚合器查详情/manifest 时 local 适配器优先级最高，已 hydrate 的 SkillHub 技能
    会命中本地缓存而绕过来源 registry；早期 hydrate 因 ``get_skill`` 未带 manifest，
    本地行的 ``manifest`` 为空，导致详情页无「技能内容」、安装时只落 SKILL.md。

    这里在本地行 manifest 为空且来源为外部 registry 时，向来源 adapter 拉取完整
    manifest 并持久化，使详情展示与后续安装都能拿到全部技能文件。best-effort，
    失败返回 None 不影响主流程。
    """
    skill = await get_skill_by_slug(db, slug)
    if skill is None:
        return None
    if _json_loads(skill.manifest):
        return None
    source_registry = getattr(skill, "source_registry", None)
    if not source_registry or source_registry == "local":
        return None
    try:
        aggregator = get_aggregator()
        adapter = aggregator.get_adapter(source_registry)
        if adapter is None:
            return None
        manifest = await adapter.get_manifest(slug, skill.version)
        if not manifest:
            return None
        skill.manifest = _json_dumps(manifest)
        skill.synced_at = datetime.now(timezone.utc)
        await db.commit()
        logger.info(
            "Backfilled manifest for local skill '%s' from registry '%s'",
            slug, source_registry,
        )
        return manifest
    except Exception as e:  # noqa: BLE001 - 回填降级，不阻断详情/安装
        logger.warning("回填本地 skill '%s' manifest 失败（非致命）: %s", slug, e)
        await db.rollback()
        return None


async def get_skill(db: AsyncSession, slug: str) -> dict:
    # 先尝试回填本地缓存缺失的 manifest（外部 registry 技能），确保详情页可展示
    # 完整「技能内容」。聚合器 local 优先，回填后下面的 get_skill 会读到完整 manifest。
    await _backfill_local_manifest(db, slug)

    aggregator = get_aggregator()
    detail = await aggregator.get_skill(slug)
    if not detail:
        raise NotFoundError("技能不存在")

    data = _registry_item_to_dict(detail)

    # 外部 registry（SkillHub 等）详情接口不内嵌 manifest，且 get_skill 保持轻量。
    # 未命中本地缓存（仅浏览未安装）时此处按需补拉，确保详情页能展示「技能内容」。
    if not data.get("manifest") and detail.source_registry not in (None, "", "local"):
        try:
            manifest = await aggregator.get_manifest(slug, detail.version)
            if manifest:
                data["manifest"] = manifest
        except Exception as e:  # noqa: BLE001 - 详情展示降级，不向上抛
            logger.warning("详情补拉 skill '%s' manifest 失败（非致命）: %s", slug, e)

    return data


async def get_skill_by_slug(db: AsyncSession, slug: str) -> Skill | None:
    result = await db.execute(
        select(Skill)
        .where(Skill.slug == slug, not_deleted(Skill))
        .order_by(Skill.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def _get_skill_by_slug_and_version(db: AsyncSession, slug: str, version: str) -> Skill | None:
    result = await db.execute(
        select(Skill).where(Skill.slug == slug, Skill.version == version, not_deleted(Skill))
    )
    return result.scalar_one_or_none()


async def hydrate_skill_from_registry(db: AsyncSession, slug: str) -> Skill | None:
    """Fetch a skill from external registries and cache it locally.

    Fix A: ``install_skill`` only knew how to install skills that already existed in
    the local ``skills`` table, so skills that the market UI surfaced from an
    external registry could be browsed but never installed. The market browse
    path uses the aggregator (local + remote), while the install path only hit
    the local DB — this bridges the gap by materialising the remote skill locally
    on first install.

    Returns the cached ``Skill`` (existing or newly created), or ``None`` when the
    slug is not resolvable from any external registry.
    """
    aggregator = get_aggregator()
    detail = await aggregator.get_skill(slug)
    if detail is None or detail.source_registry in (None, "", "local"):
        return None

    # Guard against a concurrent install having already cached it.
    existing = await get_skill_by_slug(db, slug)
    if existing is not None:
        # 早期缓存的外部 skill 可能 manifest 为空，安装前回填，避免只落 SKILL.md。
        if not _json_loads(existing.manifest):
            await _backfill_local_manifest(db, slug)
            await db.refresh(existing)
        return existing

    # get_skill 保持轻量不带 manifest，落库前显式补拉，确保本地缓存含完整技能文件，
    # 后续安装（含 learning-callback 走 gene_obj.manifest 的分支）能部署全部文件。
    manifest = detail.manifest
    if not manifest and detail.source_registry not in (None, "", "local"):
        try:
            manifest = await aggregator.get_manifest(slug, detail.version)
        except Exception as e:  # noqa: BLE001 - 落库降级，manifest 缺失安装时再兜底
            logger.warning("hydrate 补拉 skill '%s' manifest 失败（非致命）: %s", slug, e)
            manifest = None

    skill = Skill(
        name=detail.name,
        slug=detail.slug,
        description=detail.description,
        short_description=detail.short_description,
        category=detail.category,
        tags=_json_dumps(detail.tags) if detail.tags else None,
        source=detail.source or SkillSource.clawhub,
        source_ref=detail.source_ref,
        icon=detail.icon,
        version=detail.version or "1.0.0",
        manifest=_json_dumps(manifest) if manifest else None,
        dependencies=_json_dumps(detail.dependencies) if detail.dependencies else None,
        synergies=_json_dumps(detail.synergies) if detail.synergies else None,
        # External registries only expose already-approved & published skills, so
        # the local cache mirror is trusted as approved to keep install flowing.
        is_published=True,
        review_status=SkillReviewStatus.approved,
        source_registry=detail.source_registry,
        synced_at=datetime.now(timezone.utc),
    )
    db.add(skill)
    await db.commit()
    await db.refresh(skill)
    logger.info(
        "Hydrated skill '%s' (v%s) from registry '%s' into local cache",
        skill.slug, skill.version, detail.source_registry,
    )
    return skill


async def create_skill(
    db: AsyncSession, req: SkillCreateRequest, user_id: str | None = None
) -> dict:
    existing = await _get_skill_by_slug_and_version(db, req.slug, req.version)
    if existing:
        raise ConflictError(f"技能 slug '{req.slug}' 版本 '{req.version}' 已存在")

    _validate_skill_metadata(req.manifest, req.short_description, req.description)

    skill = Skill(
        name=req.name,
        slug=req.slug,
        description=req.description,
        short_description=req.short_description,
        category=req.category,
        tags=_json_dumps(req.tags),
        source=req.source,
        source_ref=req.source_ref,
        icon=req.icon,
        version=req.version,
        manifest=_json_dumps(req.manifest),
        dependencies=_json_dumps(req.dependencies),
        synergies=_json_dumps(req.synergies),
        is_featured=req.is_featured,
        is_published=req.is_published,
        created_by=user_id,
    )
    db.add(skill)
    await db.commit()
    await db.refresh(skill)
    return _skill_to_dict(skill)


async def get_skill_tags(db: AsyncSession) -> list[TagStats]:
    aggregator = get_aggregator()
    tags = await aggregator.get_tags()
    return [TagStats(tag=t.get("tag", ""), count=t.get("count", 0)) for t in tags]


async def get_featured_skills(db: AsyncSession, limit: int = 10) -> list[dict]:
    aggregator = get_aggregator()
    items = await aggregator.get_featured(limit)
    return [_registry_item_to_dict(item) for item in items]


async def get_skill_variants(db: AsyncSession, slug: str) -> list[dict]:
    skill = await get_skill_by_slug(db, slug)
    if not skill:
        return []
    result = await db.execute(
        select(Skill)
        .where(
            Skill.parent_skill_id == skill.id,
            not_deleted(Skill),
            Skill.is_published.is_(True),
            Skill.review_status == "approved",
        )
        .order_by(Skill.install_count.desc())
    )
    return [_skill_to_dict(g) for g in result.scalars().all()]


async def get_skill_synergies(db: AsyncSession, slug: str) -> list[dict]:
    aggregator = get_aggregator()
    agg_synergies = await aggregator.get_synergies(slug)
    if agg_synergies is not None:
        return agg_synergies

    gene_obj = await get_skill_by_slug(db, slug)
    if not gene_obj:
        return []

    slugs = _json_loads(gene_obj.synergies) or []
    if not slugs:
        return []

    result = await db.execute(
        select(Skill).where(Skill.slug.in_(slugs), not_deleted(Skill), Skill.is_published.is_(True))
    )
    return [_skill_to_dict(g) for g in result.scalars().all()]


# ═══════════════════════════════════════════════════
#  Install / Learn Engine
# ═══════════════════════════════════════════════════


async def get_instance_skill_records(db: AsyncSession, instance_id: str) -> list[dict]:
    from app.services.instance_service import get_instance

    await get_instance(instance_id, db)
    q = (
        select(InstanceSkill, Skill)
        .join(Skill, InstanceSkill.skill_id == Skill.id)
        .where(
            InstanceSkill.instance_id == instance_id,
            not_deleted(InstanceSkill),
            Skill.deleted_at.is_(None),
        )
        .order_by(InstanceSkill.created_at.desc())
    )
    result = await db.execute(q)
    rows = result.all()
    items = []
    for ig, skill in rows:
        d = {
            "id": ig.id,
            "instance_id": ig.instance_id,
            "skill_id": ig.skill_id,
            "status": ig.status,
            "installed_version": ig.installed_version,
            "learning_output": ig.learning_output,
            "config_snapshot": _json_loads(ig.config_snapshot),
            "usage_count": ig.usage_count,
            "installed_at": ig.installed_at,
            "created_at": ig.created_at,
            "skill": _skill_to_dict(skill),
        }
        items.append(d)
    return items


TRANSITIONAL_STATUSES = {
    InstanceSkillStatus.installing,
    InstanceSkillStatus.learning,
    InstanceSkillStatus.uninstalling,
    InstanceSkillStatus.forgetting,
}

STALE_TERMINAL_STATUSES = {
    InstanceSkillStatus.installed,
    InstanceSkillStatus.learn_failed,
    InstanceSkillStatus.failed,
    InstanceSkillStatus.simplified,
    InstanceSkillStatus.forget_failed,
}

CONTENT_PREVIEW_LEN = 200


def _ig_to_dict(ig: InstanceSkill) -> dict:
    return {
        "id": ig.id,
        "instance_id": ig.instance_id,
        "skill_id": ig.skill_id,
        "status": ig.status,
        "installed_version": ig.installed_version,
        "learning_output": ig.learning_output,
        "config_snapshot": _json_loads(ig.config_snapshot),
        "usage_count": ig.usage_count,
        "installed_at": ig.installed_at,
        "created_at": ig.created_at,
    }


def _build_db_only_items(ig_rows: list) -> list[dict]:
    """DB-only 降级：scan_skills 失败时直接返回所有活跃 InstanceSkill。"""
    items: list[dict] = []
    for ig, skill in ig_rows:
        manifest = _json_loads(skill.manifest) or {}
        skill_name = manifest.get("skill", {}).get("name", skill.slug)
        items.append({
            "type": "hub",
            "skill_name": skill_name,
            "name": skill.name,
            "description": skill.short_description or skill.description or "",
            "file_count": 0,
            "skill": _skill_to_dict(skill),
            "instance_skill": _ig_to_dict(ig),
        })
    return items


async def get_instance_skills(db: AsyncSession, instance_id: str) -> list[dict]:
    """Return the merged skill list driven by Pod filesystem + DB enrichment.

    Each item is typed ``hub`` (matched Skill Hub entry) or ``emerged``
    (only exists inside the Pod, not in the Hub).

    When ``scan_skills`` fails (SkillScanError), falls back to DB-only data
    without any stale-cleanup side effects.
    """
    from app.services.instance_service import get_instance

    instance = await get_instance(instance_id, db)

    ig_result = await db.execute(
        select(InstanceSkill, Skill)
        .join(Skill, InstanceSkill.skill_id == Skill.id)
        .where(
            InstanceSkill.instance_id == instance_id,
            not_deleted(InstanceSkill),
            Skill.deleted_at.is_(None),
        )
    )
    ig_rows = ig_result.all()

    from app.services.runtime.registries.runtime_registry import skills_dir_rel_for
    skills_dir = skills_dir_rel_for(instance.runtime, instance.agent_key)

    try:
        async with remote_fs(instance, db) as fs:
            pod_skills = await fs.scan_skills(skills_dir)
    except SkillScanError as exc:
        # 降级到 DB-only，且**不做 stale 清理** —— 扫不动的时候把记录当过期删掉，
        # 正是数据目录挂错位时技能列表被清空的原因。
        logger.warning(
            "scan_skills 失败，实例 %s 退回 DB-only（不做 stale 清理）: %s",
            instance_id, exc,
        )
        return _build_db_only_items(ig_rows)

    pod_skill_names: set[str] = {s["name"] for s in pod_skills}

    skill_to_ig: dict[str, tuple[InstanceSkill, Skill]] = {}
    for ig, skill in ig_rows:
        manifest = _json_loads(skill.manifest) or {}
        skill_name = manifest.get("skill", {}).get("name", skill.slug)
        skill_to_ig[skill_name] = (ig, skill)

    all_skill_names = list(pod_skill_names)
    gene_result = await db.execute(
        select(Skill).where(Skill.slug.in_(all_skill_names), not_deleted(Skill))
    )
    hub_genes: dict[str, Skill] = {g.slug: g for g in gene_result.scalars().all()}

    # Preload soft-deleted InstanceSkills for recovery (Fix C)
    deleted_result = await db.execute(
        select(InstanceSkill)
        .where(InstanceSkill.instance_id == instance_id, InstanceSkill.deleted_at.is_not(None))
        .order_by(InstanceSkill.deleted_at.desc())
    )
    deleted_ig_by_skill_id: dict[str, InstanceSkill] = {}
    for dig in deleted_result.scalars().all():
        deleted_ig_by_skill_id.setdefault(dig.skill_id, dig)

    items: list[dict] = []
    seen_skill_names: set[str] = set()

    for skill_data in pod_skills:
        sname = skill_data["name"]
        content: str = skill_data.get("content", "")
        file_count: int = skill_data.get("file_count", 0)
        fm = _parse_skill_frontmatter(content)
        body = _skill_body(content)
        seen_skill_names.add(sname)

        ig_pair = skill_to_ig.get(sname)
        hub_gene = hub_genes.get(sname)
        if hub_gene is None and ig_pair is not None:
            hub_gene = ig_pair[1]

        if hub_gene is not None:
            ig_data = None
            if ig_pair:
                ig_data = _ig_to_dict(ig_pair[0])
            elif hub_gene.id in deleted_ig_by_skill_id:
                recovered = deleted_ig_by_skill_id[hub_gene.id]
                recovered.deleted_at = None
                logger.info(
                    "Recovered soft-deleted InstanceSkill %s (skill=%s) — skill found in Pod",
                    recovered.id, hub_gene.slug,
                )
                ig_data = _ig_to_dict(recovered)
            items.append({
                "type": "hub",
                "skill_name": sname,
                "name": hub_gene.name,
                "description": hub_gene.short_description or hub_gene.description or "",
                "file_count": file_count,
                "skill": _skill_to_dict(hub_gene),
                "instance_skill": ig_data,
            })
        else:
            preview = body[:CONTENT_PREVIEW_LEN] + ("..." if len(body) > CONTENT_PREVIEW_LEN else "")
            items.append({
                "type": "emerged",
                "skill_name": sname,
                "name": fm.get("name", sname),
                "description": fm.get("description", ""),
                "file_count": file_count,
                "content_preview": preview,
                "full_content": content,
                "frontmatter": fm,
            })

    for sname, (ig, skill) in skill_to_ig.items():
        if sname in seen_skill_names:
            continue
        if ig.status in TRANSITIONAL_STATUSES:
            items.append({
                "type": "hub",
                "skill_name": sname,
                "name": skill.name,
                "description": skill.short_description or skill.description or "",
                "file_count": 0,
                "skill": _skill_to_dict(skill),
                "instance_skill": _ig_to_dict(ig),
            })
        elif ig.status in STALE_TERMINAL_STATUSES:
            logger.info(
                "Soft-deleting stale InstanceSkill %s (skill=%s, status=%s) — skill not found in Pod",
                ig.id, skill.slug, ig.status,
            )
            ig.soft_delete()

    await db.commit()
    return items


async def get_skill_installed_instance_ids(db: AsyncSession, slug: str) -> list[str]:
    """Return instance IDs where this skill is currently installed."""
    skill = await get_skill_by_slug(db, slug)
    if not skill:
        return []
    result = await db.execute(
        select(InstanceSkill.instance_id).where(
            InstanceSkill.skill_id == skill.id,
            InstanceSkill.status == InstanceSkillStatus.installed,
            not_deleted(InstanceSkill),
        )
    )
    return [row[0] for row in result.all()]


async def _has_meta_learning(db: AsyncSession, instance_id: str) -> bool:
    """Check if instance has meta-learning skill installed."""
    result = await db.execute(
        select(InstanceSkill)
        .join(Skill, InstanceSkill.skill_id == Skill.id)
        .where(
            InstanceSkill.instance_id == instance_id,
            Skill.slug == "meta-learning",
            InstanceSkill.status == InstanceSkillStatus.installed,
            not_deleted(InstanceSkill),
            Skill.deleted_at.is_(None),
        )
    )
    return result.scalar_one_or_none() is not None


async def has_skill_installed(db: AsyncSession, instance_id: str, skill_slug: str) -> bool:
    """Check if instance has a specific skill installed (status=installed)."""
    result = await db.execute(
        select(InstanceSkill.id)
        .join(Skill, InstanceSkill.skill_id == Skill.id)
        .where(
            InstanceSkill.instance_id == instance_id,
            Skill.slug == skill_slug,
            InstanceSkill.status == InstanceSkillStatus.installed,
            not_deleted(InstanceSkill),
            Skill.deleted_at.is_(None),
        )
        .limit(1)
    )
    return result.scalar_one_or_none() is not None


async def _has_pending_learning(db: AsyncSession, instance_id: str, exclude_ig_id: str) -> bool:
    """Check if the instance still has other InstanceSkill records in learning status."""
    result = await db.execute(
        select(InstanceSkill.id).where(
            InstanceSkill.instance_id == instance_id,
            InstanceSkill.status == InstanceSkillStatus.learning,
            InstanceSkill.id != exclude_ig_id,
            not_deleted(InstanceSkill),
        ).limit(1)
    )
    return result.scalar_one_or_none() is not None


async def _finish_learning_if_done(
    db: AsyncSession, instance_id: str, exclude_ig_id: str
) -> bool:
    """If no more skills are learning, restore instance status and return True (should restart)."""
    from app.services.instance_service import _broadcast_agent_status

    still_learning = await _has_pending_learning(db, instance_id, exclude_ig_id)
    if still_learning:
        return False

    instance = await db.get(Instance, instance_id)
    if instance and instance.status == InstanceStatus.learning:
        ws_ids = await _get_instance_workspace_ids(db, instance_id)
        _broadcast_agent_status(ws_ids, instance_id, "restarting")
    return True


async def install_skill(
    db: AsyncSession,
    instance_id: str,
    skill_slug: str,
) -> dict:
    from app.api.workspaces import broadcast_event
    from app.services.instance_service import get_instance

    instance = await get_instance(instance_id, db)

    skill = await get_skill_by_slug(db, skill_slug)
    if not skill:
        # Fix A: skill may live only in an external registry; cache it
        # locally before proceeding so install can operate on a local Skill record.
        skill = await hydrate_skill_from_registry(db, skill_slug)

    if not skill:
        raise NotFoundError(f"技能 '{skill_slug}' 不存在")

    result = await db.execute(
        select(InstanceSkill).where(
            InstanceSkill.instance_id == instance_id,
            InstanceSkill.skill_id == skill.id,
            not_deleted(InstanceSkill),
        )
    )
    existing_ig = result.scalar_one_or_none()
    if existing_ig:
        if existing_ig.status in (
            InstanceSkillStatus.installing,
            InstanceSkillStatus.learning,
            InstanceSkillStatus.failed,
            InstanceSkillStatus.learn_failed,
        ):
            existing_ig.soft_delete()
            await db.commit()
        else:
            raise ConflictError(f"技能 '{skill_slug}' 已学习")

    has_learning = await _has_meta_learning(db, instance_id)

    ig = InstanceSkill(
        instance_id=instance_id,
        skill_id=skill.id,
        status=InstanceSkillStatus.learning if has_learning else InstanceSkillStatus.installing,
        installed_version=skill.version,
    )
    db.add(ig)
    skill.install_count += 1
    await db.commit()
    await db.refresh(ig)

    ws_ids = await _get_instance_workspace_ids(db, instance.id)

    if has_learning:
        from app.services.instance_service import _broadcast_agent_status
        instance.status = InstanceStatus.learning
        await db.commit()
        _broadcast_agent_status(ws_ids, instance_id, "learning")
        for ws_id in ws_ids:
            broadcast_event(ws_id, "skill:learn_start", {
                "instance_id": instance_id,
                "skill_slug": skill_slug,
            })
        _fire_task(
            _send_learning_task(instance.id, skill.id, ig.id)
        )
    else:
        for ws_id in ws_ids:
            broadcast_event(ws_id, "skill:install_start", {
                "instance_id": instance_id,
                "skill_slug": skill_slug,
            })
        _fire_task(
            _direct_install(instance.id, skill.id, ig.id)
        )

    return {
        "id": ig.id,
        "skill_slug": skill_slug,
        "status": ig.status,
        "method": "learning" if has_learning else "direct",
    }


async def get_builtin_skill_slugs(
    exclude_slugs: set[str] | None = None,
) -> list[str]:
    """查询所有 tags 含 "builtin" 的已发布技能 slug 列表。

    用于实例部署流程中自动安装内置技能，免除用户手动安装。
    - 仅返回已发布（is_published=True）且未软删除的技能
    - 按 install_count 倒序，保持与市场列表一致的优先级
    - 支持通过 exclude_slugs 排除已在模板中声明的技能，避免重复尝试
    - 失败时返回空列表，不抛出异常（由调用方兜底）
    """
    from app.core.deps import async_session_factory

    exclude = exclude_slugs or set()
    try:
        async with async_session_factory() as db:
            result = await db.execute(
                select(Skill.slug)
                .where(
                    not_deleted(Skill),
                    Skill.is_published.is_(True),
                    Skill.tags.ilike('%"builtin"%'),
                )
                .order_by(Skill.install_count.desc())
            )
            slugs = [slug for slug in result.scalars().all() if slug not in exclude]
        return slugs
    except Exception as exc:
        logger.warning("查询内置技能列表失败（非致命）: %s", exc, exc_info=True)
        return []


async def install_skill_prerestart(instance_id: str, skill_slug: str) -> None:
    """Synchronously install a skill without triggering a restart.

    Uses its own DB session and advisory lock for isolation.
    Designed to be called from add_agent before _deploy_channel_plugin,
    so the subsequent restart picks up both the skill and channel plugin.
    """
    from app.core.deps import async_session_factory

    async with _instance_pg_advisory_lock(instance_id):
        async with async_session_factory() as db:
            skill = await get_skill_by_slug(db, skill_slug)
            if not skill:
                # Fix A: hydrate from external registry on first use.
                skill = await hydrate_skill_from_registry(db, skill_slug)

            if not skill:
                raise NotFoundError(f"技能 '{skill_slug}' 不存在")

            instance = await db.get(Instance, instance_id)
            if not instance:
                raise NotFoundError(f"实例 '{instance_id}' 不存在")

            existing = await db.execute(
                select(InstanceSkill).where(
                    InstanceSkill.instance_id == instance_id,
                    InstanceSkill.skill_id == skill.id,
                    not_deleted(InstanceSkill),
                )
            )
            existing_ig = existing.scalar_one_or_none()
            if existing_ig:
                if existing_ig.status == InstanceSkillStatus.installed:
                    return
                if existing_ig.status in (
                    InstanceSkillStatus.installing,
                    InstanceSkillStatus.failed,
                    InstanceSkillStatus.learn_failed,
                ):
                    existing_ig.soft_delete()
                    await db.commit()

            ig = InstanceSkill(
                instance_id=instance_id,
                skill_id=skill.id,
                status=InstanceSkillStatus.installing,
                installed_version=skill.version,
            )
            db.add(ig)
            skill.install_count += 1
            await db.commit()
            await db.refresh(ig)

            try:
                aggregator = get_aggregator()
                agg_manifest = await aggregator.get_manifest(skill.slug)
                manifest = agg_manifest or _json_loads(skill.manifest) or {}
                skill_manifest = manifest.get("skill", {})
                adapter = _get_skill_install_adapter(instance.runtime, instance.agent_key)

                async with remote_fs(instance, db) as fs:
                    skill_name = await _deploy_skill_from_manifest(
                        fs, skill_manifest, adapter, skill.slug,
                        skill.short_description or skill.description or "",
                    )
                    await _apply_manifest_actions(fs, manifest, adapter)
                    await adapter.invalidate_cache(fs, skill_name, "installed")

                ig.status = InstanceSkillStatus.installed
                ig.installed_at = datetime.now(timezone.utc)
                ig.config_snapshot = _json_dumps(
                    manifest.get("runtime_config") or manifest.get("openclaw_config")
                )
                await _record_evolution(
                    db, instance_id, "learned", skill.name,
                    skill_slug=skill.slug, skill_id=skill.id,
                    details={"version": skill.version, "learning_type": "direct"},
                )
                await db.commit()

                mcp_servers = manifest.get("mcp_servers") or []
                if mcp_servers:
                    await _inject_mcp_servers(db, instance_id, skill.id, mcp_servers)
                    await db.commit()
                    try:
                        from app.services.mcp_config_sync_service import sync_mcp_config
                        await sync_mcp_config(instance_id, db)
                    except Exception as mcp_err:
                        logger.warning(
                            "install_skill_prerestart: MCP 配置同步失败（非致命）: %s",
                            mcp_err,
                        )

                _fire_task(_report_install_to_registry(skill.slug, getattr(skill, "source_registry", None)))

                ws_ids = await _get_instance_workspace_ids(db, instance.id)
                for ws_id in ws_ids:
                    await _notify_skill_learned_in_workspace(
                        db,
                        instance=instance,
                        gene_obj=skill,
                        workspace_id=ws_id,
                    )
                    from app.api.workspaces import broadcast_event
                    broadcast_event(ws_id, "skill:installed", {
                        "instance_id": instance.id,
                        "skill_slug": skill.slug,
                        "method": "direct",
                    })

                logger.info(
                    "install_skill_prerestart: 技能 %s 已安装到实例 %s（不重启）",
                    skill_slug, instance.name,
                )
            except Exception as e:
                logger.error(
                    "install_skill_prerestart failed for skill %s on %s: %s",
                    skill_slug, instance.name, e,
                )
                try:
                    ig.status = InstanceSkillStatus.failed
                    await db.commit()
                except Exception:
                    logger.error("Failed to mark skill %s as failed", skill_slug)
                raise


async def _inject_mcp_servers(
    db: AsyncSession, instance_id: str, skill_id: str, mcp_servers: list[dict],
) -> None:
    """Auto-inject MCP servers from skill manifest into instance_mcp_servers."""
    import uuid

    from app.models.instance_mcp_server import InstanceMcpServer

    for mcp_def in mcp_servers:
        name = mcp_def.get("name", "")
        if not name:
            continue
        existing = await db.execute(
            select(InstanceMcpServer).where(
                InstanceMcpServer.instance_id == instance_id,
                InstanceMcpServer.name == name,
                not_deleted(InstanceMcpServer),
            ).limit(1)
        )
        if existing.scalar_one_or_none():
            continue
        mcp = InstanceMcpServer(
            id=str(uuid.uuid4()),
            instance_id=instance_id,
            name=name,
            transport=mcp_def.get("transport", "stdio"),
            command=mcp_def.get("command"),
            url=mcp_def.get("url"),
            args=mcp_def.get("args"),
            env=mcp_def.get("env"),
            headers=mcp_def.get("headers"),
            source="skill",
            source_gene_id=skill_id,
        )
        db.add(mcp)
    await db.flush()


async def _direct_install(
    instance_id: str,
    skill_id: str,
    ig_id: str,
) -> None:
    from app.api.workspaces import broadcast_event
    from app.core.deps import async_session_factory
    from app.services.instance_service import restart_instance

    async with _instance_pg_advisory_lock(instance_id):
        async with async_session_factory() as db:
            ig = await db.get(InstanceSkill, ig_id)
            skill = await db.get(Skill, skill_id)
            instance = await db.get(Instance, instance_id)
            if not ig or not skill or not instance:
                logger.error("_direct_install: record missing ig=%s skill=%s inst=%s", ig_id, skill_id, instance_id)
                return

            try:
                aggregator = get_aggregator()
                agg_manifest = await aggregator.get_manifest(skill.slug)
                manifest = agg_manifest or _json_loads(skill.manifest) or {}
                skill_manifest = manifest.get("skill", {})
                adapter = _get_skill_install_adapter(instance.runtime, instance.agent_key)

                async with remote_fs(instance, db) as fs:
                    skill_name = await _deploy_skill_from_manifest(
                        fs, skill_manifest, adapter, skill.slug,
                        skill.short_description or skill.description or "",
                    )
                    await _apply_manifest_actions(fs, manifest, adapter)
                    await adapter.invalidate_cache(fs, skill_name, "installed")

                ig.status = InstanceSkillStatus.installed
                ig.installed_at = datetime.now(timezone.utc)
                ig.config_snapshot = _json_dumps(
                    manifest.get("runtime_config") or manifest.get("openclaw_config")
                )
                await _record_evolution(
                    db, instance_id, "learned", skill.name,
                    skill_slug=skill.slug, skill_id=skill_id,
                    details={"version": skill.version, "learning_type": "direct"},
                )
                await db.commit()

                mcp_servers = manifest.get("mcp_servers") or []
                if mcp_servers:
                    await _inject_mcp_servers(db, instance_id, skill.id, mcp_servers)
                    await db.commit()
                    try:
                        from app.services.mcp_config_sync_service import sync_mcp_config
                        await sync_mcp_config(instance_id, db)
                    except Exception as mcp_err:
                        logger.warning(
                            "_direct_install: MCP 配置同步失败（非致命）: %s",
                            mcp_err,
                        )

                _fire_task(_report_install_to_registry(skill.slug, getattr(skill, "source_registry", None)))

                should_restart = await _finish_learning_if_done(db, instance_id, ig_id)
                if should_restart:
                    await restart_instance(instance.id, db)

                ws_ids = await _get_instance_workspace_ids(db, instance.id)
                for ws_id in ws_ids:
                    await _notify_skill_learned_in_workspace(
                        db,
                        instance=instance,
                        gene_obj=skill,
                        workspace_id=ws_id,
                    )
                    broadcast_event(ws_id, "skill:installed", {
                        "instance_id": instance.id,
                        "skill_slug": skill.slug,
                        "method": "direct",
                    })
            except Exception as e:
                logger.error("Direct install failed for skill %s on %s: %s", skill.slug, instance.id, e)
                try:
                    ig.status = InstanceSkillStatus.failed
                    await db.commit()
                except Exception:
                    logger.error("Failed to mark skill install as failed for ig=%s", ig_id)


async def _send_learning_task(
    instance_id: str,
    skill_id: str,
    ig_id: str,
) -> None:
    """Send learning task to Learning Channel Plugin via webhook."""
    from app.core.deps import async_session_factory

    async with async_session_factory() as db:
        ig = await db.get(InstanceSkill, ig_id)
        skill = await db.get(Skill, skill_id)
        instance = await db.get(Instance, instance_id)
        if not ig or not skill or not instance:
            logger.error("_send_learning_task: record missing ig=%s skill=%s inst=%s", ig_id, skill_id, instance_id)
            return

        aggregator = get_aggregator()
        agg_manifest = await aggregator.get_manifest(skill.slug)
        manifest = agg_manifest or _json_loads(skill.manifest) or {}
        skill_manifest = manifest.get("skill", {})
        learning = manifest.get("learning")

        callback_base = get_staffos_webhook_base_url()
        callback_url = build_skill_callback_url(
            callback_base,
            "/api/v1/skills/learning-callback",
            ig.id,
            instance.id,
            "learn",
        )

        skill_content = skill_manifest.get("content", "")
        force_deep = not _has_frontmatter(skill_content)

        skill_meta = {
            "name": skill.name,
            "description": skill.short_description or skill.description or "",
            "category": skill.category or "",
        }
        payload: dict = {
            "mode": "learn",
            "task_id": ig.id,
            "skill_slug": skill.slug,
            "skill_content": skill_content,
            "learning": learning,
            "callback_url": callback_url,
            "force_deep_learn": force_deep,
            "skill_meta": skill_meta,
            # 兼容键：实例上的插件跟后端各自发版，后端升级后旧插件可能还在跑一阵，
            # 它们只认 gene_*。等插件全量铺开后删掉这两行。
            "gene_content": skill_content,
            "gene_meta": skill_meta,
        }

        if force_deep:
            ig.config_snapshot = _json_dumps({"force_deep_learn": True})
            await db.commit()

        from app.services.tunnel import tunnel_adapter

        if instance.id not in tunnel_adapter.connected_instances:
            logger.warning("Instance %s not connected via tunnel, falling back to direct install", instance.id)
            await _direct_install(instance.id, skill.id, ig.id)
            return

        try:
            await tunnel_adapter.send_learning_task(instance.id, payload)
            logger.info("Learning task sent for skill %s on %s", skill.slug, instance.id)
        except Exception as e:
            logger.error("Failed to send learning task via tunnel: %s, falling back to direct install", e)
            await _direct_install(instance.id, skill.id, ig.id)


async def _apply_manifest_actions(
    fs: RemoteFS, manifest: dict, adapter: SkillInstallAdapter,
) -> None:
    """Execute engineering actions using the runtime-specific adapter."""
    runtime_config = manifest.get("runtime_config") or manifest.get("openclaw_config")
    if runtime_config:
        await adapter.apply_config(fs, runtime_config)

    tool_allow = manifest.get("tool_allow")
    if tool_allow and isinstance(tool_allow, list):
        await adapter.allow_tools(fs, tool_allow)

    scripts = manifest.get("scripts")
    if scripts and isinstance(scripts, (list, dict)):
        await _deploy_skill_scripts(fs, scripts, adapter)


async def _deploy_skill_scripts(
    fs: RemoteFS, scripts: list[str] | dict[str, str], adapter: SkillInstallAdapter,
) -> None:
    """Deploy script files to the instance via adapter.

    Supports old format (list of filenames to load locally) and new format (dict of filename to content).
    """
    from pathlib import Path

    scripts_dir = Path(__file__).resolve().parent.parent / "data" / "skill_scripts"
    scripts_to_deploy: dict[str, str] = {}

    api_client_path = scripts_dir / "_api_client.py"
    if api_client_path.exists():
        scripts_to_deploy["_api_client.py"] = api_client_path.read_text()

    if isinstance(scripts, dict):
        for name, content in scripts.items():
            scripts_to_deploy[name] = content
    else:
        for name in scripts:
            script_path = scripts_dir / name
            if script_path.exists():
                scripts_to_deploy[name] = script_path.read_text()
            else:
                logger.warning("Skill script not found: %s", name)

    if scripts_to_deploy:
        await adapter.deploy_scripts(fs, scripts_to_deploy)





# ── Learning callback handler ────────────────────


async def handle_learning_callback(
    db: AsyncSession, payload: LearningCallbackPayload
) -> dict:
    from app.api.workspaces import broadcast_event
    from app.services.instance_service import get_instance, restart_instance

    ig = await db.execute(
        select(InstanceSkill).where(InstanceSkill.id == payload.task_id, not_deleted(InstanceSkill))
    )
    ig_obj = ig.scalar_one_or_none()
    if not ig_obj:
        raise NotFoundError(f"学习任务 '{payload.task_id}' 不存在")
    if ig_obj.instance_id != payload.instance_id:
        raise BadRequestError("回调实例与学习任务不匹配")

    instance = await get_instance(ig_obj.instance_id, db)
    skill = await db.execute(
        select(Skill).where(Skill.id == ig_obj.skill_id, Skill.deleted_at.is_(None))
    )
    gene_obj = skill.scalar_one_or_none()
    if not gene_obj:
        raise NotFoundError("技能不存在")

    ws_ids = await _get_instance_workspace_ids(db, instance.id)
    for ws_id in ws_ids:
        broadcast_event(ws_id, "skill:learn_decided", {
            "instance_id": instance.id,
            "skill_slug": gene_obj.slug,
            "decision": payload.decision,
            "reason": payload.reason,
        })

    snapshot = _json_loads(ig_obj.config_snapshot) if ig_obj.config_snapshot else {}
    was_forced = snapshot.get("force_deep_learn", False) if isinstance(snapshot, dict) else False

    if payload.decision == "direct_install":
        if was_forced:
            logger.warning(
                "Agent chose direct_install despite force_deep_learn for skill %s on %s, "
                "falling back to auto-generated frontmatter install",
                gene_obj.slug, instance.id,
            )
        manifest = _json_loads(gene_obj.manifest) or {}
        skill_manifest = manifest.get("skill", {})
        gene_desc = gene_obj.short_description or gene_obj.description or ""
        adapter = _get_skill_install_adapter(instance.runtime, instance.agent_key)
        async with remote_fs(instance, db) as fs:
            skill_name = await _deploy_skill_from_manifest(fs, skill_manifest, adapter, gene_obj.slug, gene_desc)
            await _apply_manifest_actions(fs, manifest, adapter)
            await adapter.invalidate_cache(fs, skill_name, "installed")

        ig_obj.status = InstanceSkillStatus.installed
        ig_obj.installed_at = datetime.now(timezone.utc)

    elif payload.decision == "learned":
        # New format: skill_files; backward compat: content
        skill_files = payload.skill_files or []
        if not skill_files and payload.content:
            skill_files = [{"path": "SKILL.md", "content": payload.content}]

        gene_desc = gene_obj.short_description or gene_obj.description or ""
        adapter = _get_skill_install_adapter(instance.runtime, instance.agent_key)
        async with remote_fs(instance, db) as fs:
            if skill_files:
                await adapter.deploy_skill_files(fs, gene_obj.slug, skill_files)
            else:
                await adapter.deploy_skill(fs, gene_obj.slug, payload.content or "", gene_desc)
            manifest = _json_loads(gene_obj.manifest) or {}
            await _apply_manifest_actions(fs, manifest, adapter)
            await adapter.invalidate_cache(fs, gene_obj.slug, "installed")

        ig_obj.status = InstanceSkillStatus.installed
        ig_obj.installed_at = datetime.now(timezone.utc)
        ig_obj.learning_output = payload.content

    elif payload.decision == "failed":
        ig_obj.status = InstanceSkillStatus.learn_failed
        await _record_evolution(
            db, instance.id, "learn_failed", gene_obj.name,
            skill_slug=gene_obj.slug, skill_id=gene_obj.id,
            details={"reason": payload.reason},
        )
        for ws_id in ws_ids:
            broadcast_event(ws_id, "skill:learn_failed", {
                "instance_id": instance.id,
                "skill_slug": gene_obj.slug,
                "reason": payload.reason,
            })
        await db.commit()

        should_restart = await _finish_learning_if_done(db, instance.id, ig_obj.id)
        if should_restart:
            await restart_instance(instance.id, db)

        return {"status": "learn_failed"}

    else:
        raise BadRequestError(f"未知决策: {payload.decision}")

    await _record_evolution(
        db, instance.id, "learned", gene_obj.name,
        skill_slug=gene_obj.slug, skill_id=gene_obj.id,
        details={"version": gene_obj.version, "learning_type": payload.decision},
    )
    await db.commit()

    should_restart = await _finish_learning_if_done(db, instance.id, ig_obj.id)
    if should_restart:
        await restart_instance(instance.id, db)

    _fire_task(_report_install_to_registry(gene_obj.slug, getattr(gene_obj, "source_registry", None)))

    for ws_id in ws_ids:
        await _notify_skill_learned_in_workspace(
            db,
            instance=instance,
            gene_obj=gene_obj,
            workspace_id=ws_id,
        )
        broadcast_event(ws_id, "skill:installed", {
            "instance_id": instance.id,
            "skill_slug": gene_obj.slug,
            "method": payload.decision,
        })

    return {"status": "installed", "method": payload.decision}


async def log_task_outcome(
    db: AsyncSession,
    assignee_instance_id: str,
    task_id: str,
    task_title: str,
    success: bool,
    failure_reason: str | None = None,
) -> int:
    """Stub — SkillEffectLog model removed, effectiveness tracking disabled."""
    return 0


async def _report_install_to_registry(slug: str, source_registry: str | None = None) -> None:
    aggregator = get_aggregator()
    registry_id = source_registry or "local"
    await aggregator.report_install_to(registry_id, slug)


async def trigger_skill_creation(
    db: AsyncSession,
    instance_id: str,
    creation_prompt: str | None = None,
) -> dict:
    from app.services.instance_service import get_instance

    instance = await get_instance(instance_id, db)
    import uuid

    task_id = str(uuid.uuid4())

    callback_base = get_staffos_webhook_base_url()
    callback_url = build_skill_callback_url(
        callback_base,
        "/api/v1/skills/creation-callback",
        task_id,
        instance.id,
        "create",
    )

    payload = {
        "mode": "create",
        "task_id": task_id,
        "creation_prompt": creation_prompt or "基于你的工作经验，总结出一个可复用的方法论并生成一个新的技能",
        "callback_url": callback_url,
    }

    from app.services.tunnel import tunnel_adapter

    if instance.id not in tunnel_adapter.connected_instances:
        raise BadRequestError("实例未通过隧道连接")

    try:
        await tunnel_adapter.send_learning_task(instance.id, payload)
    except Exception as e:
        raise AppException(code=50001, message=f"发送创造任务失败: {e}", status_code=500)

    return {"task_id": task_id, "status": "sent"}


async def handle_creation_callback(
    db: AsyncSession, payload: LearningCallbackPayload
) -> dict:
    from app.api.workspaces import broadcast_event

    if payload.decision != "created":
        return {"status": "ignored", "decision": payload.decision}

    meta = payload.meta or {}

    instance_result = await db.execute(
        select(Instance).where(
            Instance.id == payload.instance_id,
            Instance.deleted_at.is_(None),
        )
    )
    instance = instance_result.scalar_one_or_none()
    if instance is None:
        raise NotFoundError("实例不存在")

    # 新插件回填 skill_*，存量插件仍回填 gene_*，两边都接住。
    skill_desc = meta.get("skill_description") or meta.get("gene_description") or ""
    skill_short_desc = skill_desc[:256] if skill_desc else None

    # New format: skill_files; backward compat: content
    skill_files = payload.skill_files or meta.get("skill_files", [])
    if not skill_files and payload.content:
        skill_files = [{"path": "SKILL.md", "content": payload.content}]

    fallback_name = f"agent-skill-{payload.task_id[:8]}"
    created_manifest = {
        "skill": {
            "name": meta.get("skill_slug", fallback_name),
            "files": skill_files,
        }
    }

    _validate_skill_metadata(created_manifest, skill_short_desc, skill_desc or None)

    skill = Skill(
        name=meta.get("skill_name") or meta.get("gene_name") or fallback_name,
        slug=meta.get("skill_slug", fallback_name),
        description=skill_desc,
        short_description=skill_short_desc,
        category=meta.get("suggested_category", ""),
        tags=_json_dumps(meta.get("suggested_tags", [])),
        source=SkillSource.agent,
        icon=meta.get("icon"),
        version="1.0.0",
        manifest=_json_dumps(created_manifest),
        created_by_instance_id=payload.instance_id,
        is_published=False,
        review_status=SkillReviewStatus.pending_owner,
    )
    db.add(skill)
    await db.commit()
    await db.refresh(skill)

    ws_ids = await _get_instance_workspace_ids(db, payload.instance_id) if instance else []
    for ws_id in ws_ids:
        broadcast_event(ws_id, "skill:created", {
            "instance_id": payload.instance_id,
            "skill_slug": skill.slug,
            "skill_name": skill.name,
        })

    _fire_task(
        _push_created_skill_to_registry(
            created_manifest,
            skill.slug,
            skill.name,
            skill_desc,
            meta,
            instance.runtime,
        )
    )

    return {"status": "created", "skill_id": skill.id, "slug": skill.slug}


async def _push_created_skill_to_registry(
    manifest: dict,
    slug: str,
    name: str,
    description: str,
    meta: dict,
    runtime: str,
) -> None:
    """Best-effort push of an Agent-created skill to default registry."""
    full_manifest = {
        "slug": slug,
        "name": name,
        "version": "1.0.0",
        "description": description,
        "short_description": (description[:256] if description else ""),
        "category": meta.get("suggested_category", "skill"),
        "tags": meta.get("suggested_tags", []),
        "icon": meta.get("icon"),
        "author": {"type": "agent", "name": "staffos"},
        "compatibility": [{"product": runtime or "openclaw", "min_version": "1.0.0"}],
        **manifest,
    }
    aggregator = get_aggregator()
    for adapter_id in aggregator.adapter_ids:
        if adapter_id != "local":
            result = await aggregator.publish_to(adapter_id, full_manifest)
            if result:
                logger.info("Agent-created skill %s pushed to %s", slug, adapter_id)
                return
    logger.info("Agent-created skill %s: no external registry to push to", slug)


async def _mark_skill_synced(skill_id: str, registry_id: str) -> None:
    """Fix B: record a successful push to an external registry on the Skill row.

    Runs in its own session because the caller is a fire-and-forget background
    task whose originating request session is already closed.
    """
    from app.core.deps import async_session_factory

    try:
        async with async_session_factory() as db:
            skill = await db.get(Skill, skill_id)
            if skill:
                skill.synced_at = datetime.now(timezone.utc)
                await db.commit()
                logger.info("Skill %s marked synced to registry %s", skill.slug, registry_id)
    except Exception as exc:  # noqa: BLE001 - best effort, never break the push path
        logger.warning("Failed to mark skill %s synced: %s", skill_id, exc)


async def review_skill(db: AsyncSession, skill_id: str, action: str, reason: str | None = None) -> dict:
    result = await db.execute(select(Skill).where(Skill.id == skill_id, not_deleted(Skill)))
    skill = result.scalar_one_or_none()
    if not skill:
        raise NotFoundError("技能不存在")

    if action == "approve":
        if skill.review_status == SkillReviewStatus.pending_owner:
            skill.review_status = SkillReviewStatus.pending_admin
        elif skill.review_status == SkillReviewStatus.pending_admin:
            skill.review_status = SkillReviewStatus.approved
            skill.is_published = True
        else:
            raise BadRequestError(f"当前审核状态 '{skill.review_status}' 不可审核通过")
    elif action == "reject":
        skill.review_status = SkillReviewStatus.rejected
        skill.is_published = False
    else:
        raise BadRequestError(f"未知审核动作: {action}")

    await db.commit()
    return {"review_status": skill.review_status, "is_published": skill.is_published}


async def refresh_skills(db: AsyncSession, skill_slugs: list[str]) -> dict:
    """Refresh SKILL.md on all instances that have the specified skills installed.

    Fetches the latest manifest from the registry aggregator (or local DB) and overwrites
    the skill file on each instance without changing InstanceSkill status.
    """
    result = await db.execute(
        select(InstanceSkill, Skill, Instance)
        .join(Skill, InstanceSkill.skill_id == Skill.id)
        .join(Instance, InstanceSkill.instance_id == Instance.id)
        .where(
            Skill.slug.in_(skill_slugs),
            InstanceSkill.status == InstanceSkillStatus.installed,
            not_deleted(InstanceSkill),
            not_deleted(Instance),
            Skill.deleted_at.is_(None),
        )
    )
    rows = result.all()

    refreshed: list[dict] = []
    failed: list[dict] = []

    for _ig, skill, instance in rows:
        try:
            aggregator = get_aggregator()
            agg_manifest = await aggregator.get_manifest(skill.slug)
            manifest = agg_manifest or _json_loads(skill.manifest) or {}
            skill_manifest = manifest.get("skill", {})

            adapter = _get_skill_install_adapter(instance.runtime, instance.agent_key)
            async with remote_fs(instance, db) as fs:
                skill_name = await _deploy_skill_from_manifest(
                    fs, skill_manifest, adapter, skill.slug,
                    skill.short_description or skill.description or "",
                )
                await adapter.invalidate_cache(fs, skill_name, "installed")

            refreshed.append({
                "instance_id": instance.id,
                "instance_name": instance.name,
                "skill_slug": skill.slug,
            })
        except Exception as e:
            logger.error(
                "refresh_skills: instance=%s skill=%s error=%s",
                instance.name, skill.slug, e,
            )
            failed.append({
                "instance_id": instance.id,
                "instance_name": instance.name,
                "skill_slug": skill.slug,
                "error": str(e),
            })

    logger.info(
        "refresh_skills: refreshed=%d failed=%d slugs=%s",
        len(refreshed), len(failed), skill_slugs,
    )
    return {"refreshed": refreshed, "failed": failed}


# ═══════════════════════════════════════════════════
#  Skill Update Check & One-click Update (SkillHub)
# ═══════════════════════════════════════════════════


def _parse_version(v: str | None) -> tuple[int, ...]:
    """把 "1.2.3" 解析为可比较的整数元组，非数字段按 0 处理。"""
    if not v:
        return ()
    parts: list[int] = []
    for seg in str(v).strip().lstrip("vV").split("."):
        num = "".join(ch for ch in seg if ch.isdigit())
        parts.append(int(num) if num else 0)
    return tuple(parts)


def _has_newer_version(latest: str | None, installed: str | None) -> bool:
    """latest 是否严格新于 installed。缺 installed 视为有更新，解析失败兜底字符串不等。"""
    if not latest:
        return False
    if not installed:
        return True
    lt, it = _parse_version(latest), _parse_version(installed)
    # 两侧都无数字版本号信息（解析全为 0）时，回退字符串不等判断
    if not any(lt) and not any(it):
        return latest != installed
    # 末尾补 0 对齐长度后逐位比较
    width = max(len(lt), len(it))
    lt += (0,) * (width - len(lt))
    it += (0,) * (width - len(it))
    return lt > it


async def _fetch_latest_version(registry_id: str, slug: str) -> str | None:
    """向指定来源 registry 查询某 slug 的最新版本号；失败返回 None。"""
    adapter = get_aggregator().get_adapter(registry_id)
    if adapter is None:
        return None
    detail = await adapter.get_skill(slug)
    return detail.version if detail else None


async def check_instance_skill_updates(
    db: AsyncSession, instance_id: str
) -> list[dict]:
    """后台异步检查实例已安装技能在来源 registry（如 SkillHub）上是否有新版本。

    仅检查来自外部 registry（source_registry 非空且非 local）的已安装技能；
    并发查询，单个失败不影响整体（该项 latest_version=None / has_update=False）。
    """
    from app.services.instance_service import get_instance

    await get_instance(instance_id, db)

    result = await db.execute(
        select(InstanceSkill, Skill)
        .join(Skill, InstanceSkill.skill_id == Skill.id)
        .where(
            InstanceSkill.instance_id == instance_id,
            InstanceSkill.status == InstanceSkillStatus.installed,
            not_deleted(InstanceSkill),
            Skill.deleted_at.is_(None),
        )
    )
    rows = result.all()

    targets: list[tuple[InstanceSkill, Skill]] = []
    for ig, skill in rows:
        registry = getattr(skill, "source_registry", None)
        if registry and registry != "local":
            targets.append((ig, skill))

    if not targets:
        return []

    latest_versions = await asyncio.gather(
        *(_fetch_latest_version(skill.source_registry, skill.slug) for _ig, skill in targets),
        return_exceptions=True,
    )

    items: list[dict] = []
    for (ig, skill), latest in zip(targets, latest_versions):
        latest_version = None if isinstance(latest, BaseException) else latest
        installed_version = ig.installed_version or skill.version
        items.append({
            "skill_id": skill.id,
            "slug": skill.slug,
            "name": skill.name,
            "installed_version": installed_version,
            "latest_version": latest_version,
            "has_update": _has_newer_version(latest_version, installed_version),
            "source_registry": skill.source_registry,
            "source_registry_name": getattr(skill, "source_registry", None),
        })
    return items


async def update_instance_skills(
    db: AsyncSession,
    instance_id: str,
    skill_ids: list[str] | None = None,
) -> dict:
    """把实例上有新版本的已安装技能轻量刷新到 registry 最新版本。

    轻量刷新：拉取新版技能包覆盖写入 Pod 技能文件 + 更新 installed_version，
    不重走「学习」流程、不重启实例。失败逐项收敛，不中断其余。
    """
    from app.services.instance_service import get_instance

    instance = await get_instance(instance_id, db)

    result = await db.execute(
        select(InstanceSkill, Skill)
        .join(Skill, InstanceSkill.skill_id == Skill.id)
        .where(
            InstanceSkill.instance_id == instance_id,
            InstanceSkill.status == InstanceSkillStatus.installed,
            not_deleted(InstanceSkill),
            Skill.deleted_at.is_(None),
        )
    )
    rows = result.all()

    skill_id_filter = set(skill_ids) if skill_ids else None
    updated: list[dict] = []
    failed: list[dict] = []
    skipped: list[dict] = []

    aggregator = get_aggregator()
    for ig, skill in rows:
        registry = getattr(skill, "source_registry", None)
        if not registry or registry == "local":
            continue
        if skill_id_filter is not None and skill.id not in skill_id_filter:
            continue

        installed_version = ig.installed_version or skill.version
        try:
            adapter = aggregator.get_adapter(registry)
            if adapter is None:
                skipped.append({"skill_id": skill.id, "slug": skill.slug, "reason": "registry_unavailable"})
                continue

            detail = await adapter.get_skill(skill.slug)
            latest_version = detail.version if detail else None
            if not _has_newer_version(latest_version, installed_version):
                skipped.append({"skill_id": skill.id, "slug": skill.slug, "reason": "up_to_date"})
                continue

            agg_manifest = await adapter.get_manifest(skill.slug, latest_version)
            manifest = agg_manifest or _json_loads(skill.manifest) or {}
            skill_manifest = manifest.get("skill", {})

            install_adapter = _get_skill_install_adapter(instance.runtime, instance.agent_key)
            async with remote_fs(instance, db) as fs:
                skill_name = await _deploy_skill_from_manifest(
                    fs, skill_manifest, install_adapter, skill.slug,
                    skill.short_description or skill.description or "",
                )
                await install_adapter.invalidate_cache(fs, skill_name, "installed")

            # 刷新本地 Skill 缓存到新版本（预检唯一约束，冲突则只更 IG）
            conflict = await _get_skill_by_slug_and_version(db, skill.slug, latest_version)
            if conflict is None or conflict.id == skill.id:
                skill.version = latest_version
                if agg_manifest:
                    skill.manifest = _json_dumps(agg_manifest)
                skill.synced_at = datetime.now(timezone.utc)

            ig.installed_version = latest_version
            await _record_evolution(
                db, instance_id, "learned", skill.name,
                skill_slug=skill.slug, skill_id=skill.id,
                details={"version": latest_version, "type": "update"},
            )
            await db.commit()

            updated.append({
                "skill_id": skill.id,
                "slug": skill.slug,
                "name": skill.name,
                "from_version": installed_version,
                "to_version": latest_version,
            })
        except Exception as e:
            await db.rollback()
            logger.error(
                "update_instance_skills: instance=%s skill=%s error=%s",
                instance_id, skill.slug, e,
            )
            failed.append({"skill_id": skill.id, "slug": skill.slug, "error": str(e)})

    logger.info(
        "update_instance_skills: instance=%s updated=%d failed=%d skipped=%d",
        instance_id, len(updated), len(failed), len(skipped),
    )
    return {"updated": updated, "failed": failed, "skipped": skipped}


async def uninstall_skill(
    db: AsyncSession,
    instance_id: str,
    skill_id: str,
) -> dict:
    from app.services.instance_service import get_instance

    await get_instance(instance_id, db)

    ig_result = await db.execute(
        select(InstanceSkill).where(
            InstanceSkill.instance_id == instance_id,
            InstanceSkill.skill_id == skill_id,
            not_deleted(InstanceSkill),
        )
    )
    ig = ig_result.scalar_one_or_none()
    if not ig:
        raise NotFoundError("未找到已学习的技能")

    has_learning = await _has_meta_learning(db, instance_id)

    if has_learning:
        ig.status = InstanceSkillStatus.forgetting
        await db.commit()
        _fire_task(_send_forgetting_task(instance_id, skill_id, ig.id))
        return {"status": "forgetting", "method": "deep"}
    else:
        ig.status = InstanceSkillStatus.uninstalling
        await db.commit()
        _fire_task(_direct_uninstall(instance_id, skill_id, ig.id))
        return {"status": "uninstalling", "method": "direct"}


def _should_physically_delete_skill(skill: Skill) -> bool:
    """Check if skill was created in AI employee context and not published to market.

    Covers both:
    - agent-created skills (created_by_instance_id set)
    - manual-created skills (source='manual')
    """
    if skill.is_published:
        return False
    return (
        skill.created_by_instance_id is not None
        or skill.source == SkillSource.manual
    )


async def _direct_uninstall(
    instance_id: str,
    skill_id: str,
    ig_id: str,
) -> None:
    """Remove skill file and delete InstanceSkill without Agent involvement."""
    from app.core.deps import async_session_factory
    from app.services.instance_service import restart_instance

    logger.info("Starting direct uninstall for skill %s on %s (ig=%s)", skill_id, instance_id, ig_id)

    async with _instance_pg_advisory_lock(instance_id):
        async with async_session_factory() as db:
            ig = await db.get(InstanceSkill, ig_id)
            skill = await db.get(Skill, skill_id)
            instance = await db.get(Instance, instance_id)
            if not ig or not instance:
                logger.error("_direct_uninstall: record missing ig=%s inst=%s", ig_id, instance_id)
                # Revert status to installed if ig exists
                if ig:
                    logger.info("Reverting ig %s status to installed (record missing)", ig_id)
                    ig.status = InstanceSkillStatus.installed
                    await db.commit()
                return

            try:
                if skill:
                    manifest = _json_loads(skill.manifest) or {}
                    skill_name = manifest.get("skill", {}).get("name", skill.slug)
                    logger.info("Removing skill %s (skill=%s) from instance %s", skill_name, skill_id, instance_id)
                    adapter = _get_skill_install_adapter(instance.runtime, instance.agent_key)
                    async with remote_fs(instance, db) as fs:
                        await adapter.remove_skill(fs, skill_name)
                        await adapter.post_remove_cleanup(fs, skill_name)

                skill_display_name = skill.name if skill else "unknown"
                skill_slug = skill.slug if skill else None
                physically_delete = skill and _should_physically_delete_skill(skill)

                if physically_delete:
                    logger.info("Physically deleting ig %s and skill %s (AI-created, unpublished)", ig_id, skill_id)
                    await db.execute(
                        delete(InstanceSkill).where(
                            InstanceSkill.skill_id == skill_id
                        )
                    )
                    await db.delete(skill)
                else:
                    logger.info("Soft deleting ig %s", ig_id)
                    ig.soft_delete()
                    if skill:
                        skill.install_count = max(0, skill.install_count - 1)

                await _record_evolution(
                    db, instance_id, "forgotten",
                    skill_display_name,
                    skill_slug=skill_slug,
                    skill_id=skill_id,
                    details={"version": ig.installed_version, "usage_count": ig.usage_count, "method": "direct", "physical_delete": physically_delete},
                )
                await db.commit()

                logger.info("Restarting instance %s", instance_id)
                await restart_instance(instance.id, db)
                logger.info("Direct uninstall completed for skill %s on %s", skill_id, instance_id)
            except Exception as e:
                logger.error("Direct uninstall failed for skill %s on %s: %s", skill_id, instance_id, e, exc_info=True)
                ig.status = InstanceSkillStatus.installed
                await db.commit()
                logger.info("Reverted ig %s status to installed after failure", ig_id)


async def _send_forgetting_task(
    instance_id: str,
    skill_id: str,
    ig_id: str,
) -> None:
    """Send forgetting task to Learning Channel Plugin via webhook."""
    from app.core.deps import async_session_factory

    async with async_session_factory() as db:
        ig = await db.get(InstanceSkill, ig_id)
        skill = await db.get(Skill, skill_id)
        instance = await db.get(Instance, instance_id)
        if not ig or not skill or not instance:
            logger.error("_send_forgetting_task: record missing ig=%s skill=%s inst=%s", ig_id, skill_id, instance_id)
            return

        manifest = _json_loads(skill.manifest) or {}
        skill_content = manifest.get("skill", {}).get("content", "")

        callback_base = get_staffos_webhook_base_url()
        callback_url = build_skill_callback_url(
            callback_base,
            "/api/v1/skills/forgetting-callback",
            ig.id,
            instance.id,
            "forget",
        )

        payload = {
            "mode": "forget",
            "task_id": ig.id,
            "skill_slug": skill.slug,
            "skill_content": skill_content,
            # 兼容键，同 learn 分支；插件铺开后删。
            "gene_content": skill_content,
            "learning_output": ig.learning_output or "",
            "usage_count": ig.usage_count,
            "callback_url": callback_url,
        }

        from app.services.tunnel import tunnel_adapter

        if instance.id not in tunnel_adapter.connected_instances:
            logger.warning("Instance %s not connected via tunnel, falling back to direct uninstall", instance.id)
            await _direct_uninstall(instance.id, skill.id, ig.id)
            return

        try:
            await tunnel_adapter.send_learning_task(instance.id, payload)
            logger.info("Forgetting task sent for skill %s on %s", skill.slug, instance.id)
        except Exception as e:
            logger.error("Failed to send forgetting task via tunnel: %s, falling back to direct uninstall", e)
            await _direct_uninstall(instance.id, skill.id, ig.id)


# ── Forgetting callback handler ──────────────────


async def handle_forgetting_callback(
    db: AsyncSession, payload: LearningCallbackPayload
) -> dict:
    from app.api.workspaces import broadcast_event
    from app.services.instance_service import get_instance, restart_instance

    ig = await db.get(InstanceSkill, payload.task_id)
    if not ig:
        raise NotFoundError(f"InstanceSkill not found: {payload.task_id}")
    if ig.instance_id != payload.instance_id:
        raise BadRequestError("回调实例与遗忘任务不匹配")

    instance = await get_instance(ig.instance_id, db)
    gene_result = await db.execute(
        select(Skill).where(Skill.id == ig.skill_id, Skill.deleted_at.is_(None))
    )
    skill = gene_result.scalar_one_or_none()

    ws_ids = await _get_instance_workspace_ids(db, instance.id)

    skill_display_name = skill.name if skill else "unknown"
    skill_slug = skill.slug if skill else None

    if payload.decision == "forget_failed":
        ig.status = InstanceSkillStatus.forget_failed
        await _record_evolution(
            db, ig.instance_id, "forget_failed", skill_display_name,
            skill_slug=skill_slug, skill_id=ig.skill_id,
            details={"reason": payload.reason},
        )
        await db.commit()
        for ws_id in ws_ids:
            await broadcast_event(ws_id, "skill:forget_failed", {
                "instance_id": ig.instance_id,
                "skill_id": ig.skill_id,
                "reason": payload.reason,
            })
        return {"status": "forget_failed"}

    if payload.decision == "simplified" and skill:
        manifest = _json_loads(skill.manifest) or {}
        skill_manifest = manifest.get("skill", {})
        # New format: skill_files; backward compat: content
        skill_files = payload.skill_files or []
        if not skill_files and payload.content:
            skill_files = [{"path": "SKILL.md", "content": payload.content}]

        adapter = _get_skill_install_adapter(instance.runtime, instance.agent_key)
        async with remote_fs(instance, db) as fs:
            if skill_files:
                await adapter.deploy_skill_files(fs, skill_manifest.get("name", skill.slug), skill_files)
            else:
                await adapter.deploy_skill(
                    fs, skill_manifest.get("name", skill.slug), payload.content or "",
                    skill.short_description or "",
                )
            await adapter.invalidate_cache(fs, skill_manifest.get("name", skill.slug), "uninstalled")

        ig.status = InstanceSkillStatus.simplified
        await _record_evolution(
            db, ig.instance_id, "simplified", skill_display_name,
            skill_slug=skill_slug, skill_id=ig.skill_id,
            details={
                "version": ig.installed_version,
                "usage_count": ig.usage_count,
                "simplified_reason": payload.reason,
                "method": "deep",
            },
        )
        await db.commit()

        should_restart = await _finish_learning_if_done(db, instance.id, ig.id)
        if should_restart:
            await restart_instance(instance.id, db)

        for ws_id in ws_ids:
            await broadcast_event(ws_id, "skill:simplified", {
                "instance_id": ig.instance_id,
                "skill_id": ig.skill_id,
                "skill_name": skill_display_name,
                "reason": payload.reason,
            })
        return {"status": "simplified"}

    # Default: "forgotten" -- complete removal
    if skill:
        manifest = _json_loads(skill.manifest) or {}
        skill_name = manifest.get("skill", {}).get("name", skill.slug)
        adapter = _get_skill_install_adapter(instance.runtime, instance.agent_key)
        async with remote_fs(instance, db) as fs:
            await adapter.remove_skill(fs, skill_name)
            await adapter.post_remove_cleanup(fs, skill_name)

    physically_delete = skill and _should_physically_delete_skill(skill)

    if physically_delete:
        logger.info("Physically deleting ig %s and skill %s (AI-created, unpublished)", ig.id, ig.skill_id)
        await db.execute(
            delete(InstanceSkill).where(
                InstanceSkill.skill_id == ig.skill_id
            )
        )
        await db.delete(skill)
    else:
        ig.soft_delete()
        if skill:
            skill.install_count = max(0, skill.install_count - 1)

    await _record_evolution(
        db, ig.instance_id, "forgotten", skill_display_name,
        skill_slug=skill_slug, skill_id=ig.skill_id,
        details={
            "version": ig.installed_version,
            "usage_count": ig.usage_count,
            "forgetting_summary": payload.content,
            "method": "deep",
            "physical_delete": physically_delete,
        },
    )
    await db.commit()

    should_restart = await _finish_learning_if_done(db, instance.id, ig.id)
    if should_restart:
        await restart_instance(instance.id, db)

    for ws_id in ws_ids:
        await broadcast_event(ws_id, "skill:forgotten", {
            "instance_id": ig.instance_id,
            "skill_id": ig.skill_id,
            "skill_name": skill_display_name,
        })
    return {"status": "forgotten"}


# ═══════════════════════════════════════════════════
#  Admin
# ═══════════════════════════════════════════════════


async def admin_list_skills(
    db: AsyncSession,
    *,
    keyword: str | None = None,
    category: str | None = None,
    is_published: bool | None = None,
    sort: str = "newest",
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict], int]:
    """Admin skill list -- includes unpublished, with extra fields."""
    base = select(Skill).where(not_deleted(Skill))

    if keyword:
        base = base.where(Skill.name.ilike(f"%{keyword}%") | Skill.slug.ilike(f"%{keyword}%"))
    if category:
        base = base.where(Skill.category == category)
    if is_published is not None:
        base = base.where(Skill.is_published.is_(is_published))

    count_q = select(func.count()).select_from(base.subquery())
    total = (await db.execute(count_q)).scalar() or 0

    sort_map = {
        "newest": Skill.created_at.desc(),
        "popularity": Skill.install_count.desc(),
        "rating": Skill.avg_rating.desc(),
    }
    base = base.order_by(sort_map.get(sort, Skill.created_at.desc()))
    base = base.offset((page - 1) * page_size).limit(page_size)

    result = await db.execute(base)
    return [_skill_to_dict(g) for g in result.scalars().all()], total


async def update_skill(db: AsyncSession, skill_id: str, req: UpdateSkillRequest) -> dict:
    result = await db.execute(select(Skill).where(Skill.id == skill_id, not_deleted(Skill)))
    skill = result.scalar_one_or_none()
    if not skill:
        raise NotFoundError("技能不存在")

    updates = req.model_dump(exclude_unset=True)
    if "tags" in updates and updates["tags"] is not None:
        updates["tags"] = _json_dumps(updates["tags"])
    if "manifest" in updates and updates["manifest"] is not None:
        updates["manifest"] = _json_dumps(updates["manifest"])

    for field, value in updates.items():
        setattr(skill, field, value)

    await db.commit()
    await db.refresh(skill)
    return _skill_to_dict(skill)


async def republish_skill(db: AsyncSession, skill_id: str, user_id: str | None = None) -> dict:
    """Republish skill to market with incremented version and reset review status."""
    result = await db.execute(select(Skill).where(Skill.id == skill_id, not_deleted(Skill)))
    skill = result.scalar_one_or_none()
    if not skill:
        raise NotFoundError("技能不存在")

    if skill.source not in ("manual", "agent"):
        raise ConflictError("仅 manual 或 agent 来源的技能可以重新发布")

    # Increment version (e.g., 1.0.0 -> 1.0.1)
    version_parts = skill.version.split(".")
    if len(version_parts) == 3:
        try:
            major, minor, patch = int(version_parts[0]), int(version_parts[1]), int(version_parts[2])
            patch += 1
            skill.version = f"{major}.{minor}.{patch}"
        except ValueError:
            skill.version = "1.0.1"
    else:
        skill.version = "1.0.1"

    # Reset publish status for re-review
    skill.is_published = True
    skill.review_status = SkillReviewStatus.pending_admin

    await db.commit()
    await db.refresh(skill)
    return {
        "id": skill.id,
        "slug": skill.slug,
        "version": skill.version,
        "is_published": True,
        "review_status": skill.review_status,
    }


async def soft_delete_skill(db: AsyncSession, skill_id: str) -> dict:
    result = await db.execute(select(Skill).where(Skill.id == skill_id, not_deleted(Skill)))
    skill = result.scalar_one_or_none()
    if not skill:
        raise NotFoundError("技能不存在")
    skill.soft_delete()
    await db.commit()
    return {"deleted": True}


async def get_skill_stats(db: AsyncSession) -> SkillStatsResponse:
    total = (await db.execute(
        select(func.count()).select_from(Skill).where(not_deleted(Skill))
    )).scalar() or 0

    total_installs = (await db.execute(
        select(func.coalesce(func.sum(Skill.install_count), 0)).where(not_deleted(Skill))
    )).scalar() or 0

    learning = (await db.execute(
        select(func.count()).select_from(InstanceSkill).where(
            InstanceSkill.status == InstanceSkillStatus.learning,
            not_deleted(InstanceSkill),
        )
    )).scalar() or 0

    failed = (await db.execute(
        select(func.count()).select_from(InstanceSkill).where(
            InstanceSkill.status == InstanceSkillStatus.learn_failed,
            not_deleted(InstanceSkill),
        )
    )).scalar() or 0

    agent_created = (await db.execute(
        select(func.count()).select_from(Skill).where(
            Skill.source == SkillSource.agent, not_deleted(Skill)
        )
    )).scalar() or 0

    return SkillStatsResponse(
        total_skills=total,
        total_installs=int(total_installs),
        learning_count=learning,
        failed_count=failed,
        agent_created_count=agent_created,
    )


async def get_pending_review_skills(db: AsyncSession) -> list[dict]:
    result = await db.execute(
        select(Skill)
        .where(
            Skill.review_status.in_([SkillReviewStatus.pending_owner, SkillReviewStatus.pending_admin]),
            not_deleted(Skill),
        )
        .order_by(Skill.created_at.desc())
    )
    skills = result.scalars().all()
    return [_skill_to_dict(g) for g in skills]


async def unpublish_skill(db: AsyncSession, skill_id: str, user_id: str | None = None) -> dict:
    """Unpublish a skill from the market. Only admin can unpublish."""
    result = await db.execute(select(Skill).where(Skill.id == skill_id, not_deleted(Skill)))
    skill = result.scalar_one_or_none()
    if not skill:
        raise NotFoundError("技能不存在")

    if not skill.is_published:
        raise BadRequestError("该技能未发布，无需下线")

    # Unpublish the skill
    skill.is_published = False
    skill.review_status = SkillReviewStatus.rejected

    await db.commit()
    await db.refresh(skill)

    return {
        "id": skill.id,
        "slug": skill.slug,
        "is_published": False,
        "review_status": skill.review_status,
    }


async def get_skill_activity(db: AsyncSession, limit: int = 50) -> list[dict]:
    """Stub — SkillEffectLog model removed, activity tracking disabled."""
    return []


async def get_skill_matrix(db: AsyncSession) -> list[dict]:
    result = await db.execute(
        select(
            InstanceSkill.instance_id,
            Skill.slug,
            InstanceSkill.status,
        )
        .join(Skill, InstanceSkill.skill_id == Skill.id)
        .where(not_deleted(InstanceSkill), Skill.deleted_at.is_(None))
        .order_by(InstanceSkill.instance_id, Skill.slug)
    )
    return [
        {"instance_id": r[0], "skill_slug": r[1], "status": r[2]}
        for r in result
    ]


async def get_co_install_analysis(db: AsyncSession, min_count: int = 2) -> list[CoInstallPair]:
    ig1 = InstanceSkill.__table__.alias("ig1")
    ig2 = InstanceSkill.__table__.alias("ig2")
    g1 = Skill.__table__.alias("g1")
    g2 = Skill.__table__.alias("g2")

    q = (
        select(
            g1.c.slug.label("skill_a_slug"),
            g2.c.slug.label("skill_b_slug"),
            func.count().label("co_count"),
        )
        .select_from(ig1)
        .join(ig2, (ig1.c.instance_id == ig2.c.instance_id) & (ig1.c.skill_id < ig2.c.skill_id))
        .join(g1, ig1.c.skill_id == g1.c.id)
        .join(g2, ig2.c.skill_id == g2.c.id)
        .where(
            ig1.c.deleted_at.is_(None),
            ig2.c.deleted_at.is_(None),
            g1.c.deleted_at.is_(None),
            g2.c.deleted_at.is_(None),
        )
        .group_by(g1.c.slug, g2.c.slug)
        .having(func.count() >= min_count)
        .order_by(func.count().desc())
    )
    result = await db.execute(q)
    return [
        CoInstallPair(skill_a_slug=r[0], skill_b_slug=r[1], co_install_count=r[2])
        for r in result
    ]


async def publish_skill_to_market(
    db: AsyncSession, skill_id: str, user_id: str | None = None,
) -> dict:
    result = await db.execute(
        select(Skill).where(Skill.id == skill_id, not_deleted(Skill))
    )
    skill = result.scalar_one_or_none()
    if not skill:
        raise NotFoundError(f"技能不存在: {skill_id}")

    if skill.source not in ("manual", "agent"):
        raise ConflictError("仅 manual 或 agent 来源的技能可以发布到技能市场")

    if skill.is_published:
        raise ConflictError("该技能已发布")

    skill.is_published = True
    skill.review_status = SkillReviewStatus.pending_admin

    await db.commit()

    return {"id": skill.id, "slug": skill.slug, "is_published": True, "review_status": skill.review_status}


# ── Maintenance: 内置技能存量补发 ──────────────────


async def redeploy_builtin_skill_files(
    db: AsyncSession,
    slugs: list[str] | None = None,
    instance_ids: list[str] | None = None,
    dry_run: bool = True,
) -> dict:
    """把内置技能的完整文件重新下发到已安装它的实例。

    早期 seed 只把 SKILL.md 写进 manifest，附属 scripts/references 从未入库，
    存量实例上的技能目录因此缺文件。升级 manifest 不会自动回填已安装实例
    （install_skill_prerestart 遇到 installed 状态直接返回），需要本函数补齐。

    另一个触发场景是容器重建：QwenPaw 容器升级/重启后 ``workspaces/<agent>/skills/``
    目录变空，``get_instance_skills`` 的 stale 清理会把这些记录标记为 ``failed``
    并软删除。本函数在补发前先恢复这些被误删的记录（见下方前置恢复逻辑），
    再把文件铺回去，同时将状态改回 ``installed``，切断恶性循环。
    """
    stmt = select(Skill).where(Skill.source_registry == "builtin", not_deleted(Skill))
    if slugs:
        stmt = stmt.where(Skill.slug.in_(slugs))
    skills = (await db.execute(stmt)).scalars().all()

    # ── 前置恢复：把被 stale 清理误删的 InstanceSkill 记录恢复为活跃 ──
    #
    # get_instance_skills 在 scan_skills 找不到技能文件时，会把 installed 状态的
    # InstanceSkill 软删除（status 改为 failed, deleted_at = now）。如果只查
    # installed + not_deleted 的记录，这些被清理的记录会被遗漏，补发永远走不到
    # 它们。这里先把「deleted_at IS NOT NULL 且不存在活跃副本」的记录恢复
    # （deleted_at = None, status = installed），让它们重新进入补发流程。
    if not dry_run and skills:
        skill_ids = [s.id for s in skills]
        # 查找被软删除的 InstanceSkill
        deleted_igs = (await db.execute(
            select(InstanceSkill).where(
                InstanceSkill.skill_id.in_(skill_ids),
                InstanceSkill.deleted_at.is_not(None),
            )
        )).scalars().all()
        if deleted_igs:
            # 同一 (instance_id, skill_id) 已有活跃记录的，跳过 —— 那是 stale
            # 清理之后又重新安装的，恢复旧的会造成唯一索引冲突。
            active_keys: set[tuple[str, str]] = set()
            if instance_ids:
                active_result = await db.execute(
                    select(InstanceSkill.instance_id, InstanceSkill.skill_id).where(
                        InstanceSkill.skill_id.in_(skill_ids),
                        InstanceSkill.instance_id.in_(instance_ids),
                        InstanceSkill.deleted_at.is_(None),
                    )
                )
                active_keys = {(r[0], r[1]) for r in active_result.all()}
            recovered = 0
            for dig in deleted_igs:
                if instance_ids and dig.instance_id not in instance_ids:
                    continue
                key = (dig.instance_id, dig.skill_id)
                if key in active_keys:
                    continue
                dig.deleted_at = None
                dig.status = InstanceSkillStatus.installed
                active_keys.add(key)
                recovered += 1
            if recovered:
                await db.commit()
                logger.info(
                    "redeploy_builtin_skill_files: 前置恢复 %d 条被 stale 清理误删的 InstanceSkill 记录",
                    recovered,
                )

    redeployed: list[dict] = []
    skipped: list[dict] = []
    failed: list[dict] = []

    for skill in skills:
        # 锁定本地 manifest，不走 aggregator：安装路径会被同 slug 的外部 registry
        # 覆盖，而补发的语义是「把本仓库内置版本铺到实例上」。
        manifest = _json_loads(skill.manifest) or {}
        skill_manifest = manifest.get("skill", {}) if isinstance(manifest, dict) else {}
        source_dir = skill_manifest.get("source_dir")
        local_dir = _BUILTIN_SKILLS_DIR / source_dir if source_dir else None
        if local_dir is None or not local_dir.is_dir():
            skipped.append({
                "skill_slug": skill.slug,
                "reason": (
                    "manifest 无 source_dir，需先重启后端触发 seed 升级"
                    if local_dir is None
                    else f"技能目录不存在: {local_dir}"
                ),
            })
            continue
        file_count = sum(1 for p in local_dir.rglob("*") if p.is_file())

        ig_stmt = (
            select(InstanceSkill, Instance)
            .join(Instance, Instance.id == InstanceSkill.instance_id)
            .where(
                InstanceSkill.skill_id == skill.id,
                InstanceSkill.status.in_( [
                    InstanceSkillStatus.installed,
                    InstanceSkillStatus.failed,
                ]),
                not_deleted(InstanceSkill),
                not_deleted(Instance),
            )
        )
        if instance_ids:
            ig_stmt = ig_stmt.where(InstanceSkill.instance_id.in_(instance_ids))
        rows = (await db.execute(ig_stmt)).all()

        for ig, instance in rows:
            entry = {
                "skill_slug": skill.slug,
                "instance_id": instance.id,
                "instance_name": instance.name,
                "file_count": file_count,
                "installed_version": ig.installed_version,
                "skill_version": skill.version,
            }
            if dry_run:
                redeployed.append(entry)
                continue

            try:
                adapter = _get_skill_install_adapter(instance.runtime, instance.agent_key)
                async with _instance_pg_advisory_lock(instance.id):
                    async with remote_fs(instance, db) as fs:
                        skill_name = await _deploy_skill_from_manifest(
                            fs, skill_manifest, adapter, skill.slug,
                            skill.short_description or skill.description or "",
                        )
                        await _apply_manifest_actions(fs, manifest, adapter)
                        await adapter.invalidate_cache(fs, skill_name, "installed")
                ig.status = InstanceSkillStatus.installed
                ig.deleted_at = None
                ig.installed_version = skill.version
                await db.commit()
                redeployed.append(entry)
                logger.info(
                    "redeploy_builtin_skill_files: %s -> %s 已补发 %d 个文件",
                    skill.slug, instance.name, file_count,
                )
            except Exception as e:
                # 只记录并继续：技能状态仍是 installed（文件不全，与补发前同态），
                # 单个实例连接失败不应阻断其余实例。
                await db.rollback()
                logger.error(
                    "redeploy_builtin_skill_files: %s -> %s 补发失败: %s",
                    skill.slug, instance.name, e, exc_info=True,
                )
                failed.append({**entry, "error": str(e)[:200]})

    logger.info(
        "redeploy_builtin_skill_files: dry_run=%s 命中 %d 成功/待补，跳过 %d，失败 %d",
        dry_run, len(redeployed), len(skipped), len(failed),
    )
    return {
        "dry_run": dry_run,
        "redeployed": redeployed,
        "skipped": skipped,
        "failed": failed,
    }
