"""KB CRUD service — org-scoped knowledge bases with visibility + workspace M2M."""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.models.base import not_deleted
from app.models.instance import Instance
from app.models.knowledge import (
    ExternalKnowledgeApi,
    KnowledgeBase,
    KnowledgeBaseAgent,
    KnowledgeBaseWorkspace,
    KnowledgeDocument,
)
from app.models.user import User
from app.models.workspace import Workspace
from app.schemas.knowledge import (
    KnowledgeBaseCreate,
    KnowledgeBaseInfo,
    KnowledgeBaseListItem,
    KnowledgeBaseUpdate,
    RetrievalConfig,
)
from app.services.knowledge import (
    chunker,
    document_service,
    external_api_service,
    permissions,
)

logger = logging.getLogger(__name__)

# 列表场景拉取 Dify 文档数的超时；短于检索超时，避免上游缓慢拖垮列表接口
EXTERNAL_DOC_COUNT_TIMEOUT_S = 8.0


# ── helpers ──────────────────────────────────────────────

async def _document_count(db: AsyncSession, kb_id: str) -> int:
    result = await db.execute(
        select(func.count(KnowledgeDocument.id)).where(
            KnowledgeDocument.kb_id == kb_id,
            not_deleted(KnowledgeDocument),
        )
    )
    return int(result.scalar_one() or 0)


async def _workspace_ids(db: AsyncSession, kb_id: str) -> list[str]:
    result = await db.execute(
        select(KnowledgeBaseWorkspace.workspace_id).where(
            KnowledgeBaseWorkspace.kb_id == kb_id,
            not_deleted(KnowledgeBaseWorkspace),
        )
    )
    return [row[0] for row in result.all()]


async def _validate_workspaces(
    db: AsyncSession, workspace_ids: list[str],
) -> list[str]:
    """确保 workspace_ids 都存在且未软删；返回去重后的 id 列表。"""
    if not workspace_ids:
        return []
    unique = list({wid for wid in workspace_ids if wid})
    result = await db.execute(
        select(Workspace.id).where(
            Workspace.id.in_(unique),
            not_deleted(Workspace),
        )
    )
    found = {row[0] for row in result.all()}
    missing = set(unique) - found
    if missing:
        raise BadRequestError(
            "包含无效的办公室", "errors.knowledge.invalid_workspace_ids",
        )
    return list(found)


async def _external_doc_counts(
    db: AsyncSession, kbs: list[KnowledgeBase],
) -> dict[str, int]:
    """批量拉取 Dify 外部知识库的上游文档数，返回 {kb_id: document_count}。

    仅 adapter_type='dify' 的连接支持文档列表；通用 external_api 规范无此能力。
    上游连接失败或响应异常时跳过对应 KB（回退到 0），不阻塞列表接口。
    """
    external = [
        kb for kb in kbs
        if kb.provider == "external" and kb.external_api_id and kb.external_knowledge_id
    ]
    if not external:
        return {}

    result = await db.execute(
        select(ExternalKnowledgeApi).where(
            ExternalKnowledgeApi.id.in_({kb.external_api_id for kb in external}),
            ExternalKnowledgeApi.adapter_type == "dify",
            not_deleted(ExternalKnowledgeApi),
        )
    )
    apis = result.scalars().all()
    if not apis:
        return {}

    from app.services.knowledge import dify_adapter

    async def _fetch(api: ExternalKnowledgeApi) -> tuple[str, dict[str, int]]:
        try:
            datasets = await dify_adapter.list_datasets(
                api, limit=100, timeout=EXTERNAL_DOC_COUNT_TIMEOUT_S,
            )
        except Exception as exc:  # noqa: BLE001 — 列表场景降级展示，不向上抛
            logger.info(
                "knowledge: fetch dify document_count failed api=%s err=%s",
                api.id, exc,
            )
            return api.id, {}
        return api.id, {d.id: d.document_count for d in datasets}

    counts_by_api = dict(await asyncio.gather(*(_fetch(api) for api in apis)))
    out: dict[str, int] = {}
    for kb in external:
        counts = counts_by_api.get(kb.external_api_id or "")
        if counts and kb.external_knowledge_id in counts:
            out[kb.id] = counts[kb.external_knowledge_id]
    return out


async def _external_api_name(db: AsyncSession, kb: KnowledgeBase) -> str | None:
    """外部 KB 返回其 API 连接名称（设置页展示用）；本地 KB 返回 None。"""
    if not kb.external_api_id:
        return None
    result = await db.execute(
        select(ExternalKnowledgeApi.name).where(
            ExternalKnowledgeApi.id == kb.external_api_id,
        )
    )
    return result.scalar_one_or_none()


def _to_info(
    kb: KnowledgeBase, document_count: int, workspace_ids: list[str], can_write: bool,
    external_api_name: str | None = None,
) -> KnowledgeBaseInfo:
    parse_cfg = chunker.parse_settings(kb.settings)
    return KnowledgeBaseInfo(
        id=kb.id,
        name=kb.name,
        description=kb.description or "",
        visibility=kb.visibility,  # type: ignore[arg-type]
        workspace_ids=workspace_ids,
        provider=kb.provider,  # type: ignore[arg-type]
        external_api_id=kb.external_api_id,
        external_api_name=external_api_name,
        external_knowledge_id=kb.external_knowledge_id,
        embedding_model=kb.embedding_model,
        embedding_dim=kb.embedding_dim,
        parse_type=parse_cfg["parse_type"],
        chunk_size=parse_cfg["chunk_size"],
        chunk_overlap=parse_cfg["chunk_overlap"],
        retrieval=RetrievalConfig.from_settings(kb.settings),
        document_count=document_count,
        created_by=kb.created_by,
        can_write=can_write,
        created_at=kb.created_at,
        updated_at=kb.updated_at,
    )


def _to_list_item(
    kb: KnowledgeBase, document_count: int, workspace_ids: list[str], can_write: bool,
) -> KnowledgeBaseListItem:
    return KnowledgeBaseListItem(
        id=kb.id,
        name=kb.name,
        description=kb.description or "",
        visibility=kb.visibility,  # type: ignore[arg-type]
        workspace_ids=workspace_ids,
        provider=kb.provider,  # type: ignore[arg-type]
        document_count=document_count,
        created_by=kb.created_by,
        can_write=can_write,
        created_at=kb.created_at,
        updated_at=kb.updated_at,
    )


async def _sync_workspace_links(
    db: AsyncSession, kb_id: str, target_ws_ids: list[str],
) -> None:
    """同步 M2M 关联表至 target_ws_ids（差集 soft-delete，新增 insert）。"""
    existing = await db.execute(
        select(KnowledgeBaseWorkspace).where(
            KnowledgeBaseWorkspace.kb_id == kb_id,
            not_deleted(KnowledgeBaseWorkspace),
        )
    )
    existing_rows = existing.scalars().all()
    existing_map = {row.workspace_id: row for row in existing_rows}
    target = set(target_ws_ids)

    # 删除多余
    for ws_id, row in existing_map.items():
        if ws_id not in target:
            row.soft_delete()
    # 新增
    for ws_id in target - set(existing_map.keys()):
        db.add(KnowledgeBaseWorkspace(kb_id=kb_id, workspace_id=ws_id))


# ── public API ───────────────────────────────────────────

async def create_kb(
    db: AsyncSession,
    user: User,
    data: KnowledgeBaseCreate,
    project_id: str | None = None,
) -> KnowledgeBaseInfo:
    target_ws_ids: list[str] = []
    if data.visibility == "workspaces":
        target_ws_ids = await _validate_workspaces(db, data.workspace_ids)
        if not target_ws_ids:
            raise BadRequestError(
                "工作区可见模式至少选择一个办公室",
                "errors.knowledge.workspaces_required",
            )

    # 外部知识库：校验 API 连接归属与 external_knowledge_id；
    # embedding / 分段配置不适用（文档能力被禁用），仅保留检索设置
    external_api_name: str | None = None
    external_knowledge_id: str | None = None
    if data.provider == "external":
        if not data.external_api_id:
            raise BadRequestError(
                "外部知识库必须选择 API 连接",
                "errors.knowledge.external_api_required",
            )
        api = await external_api_service.require_api(db, data.external_api_id)
        external_api_name = api.name
        external_knowledge_id = (data.external_knowledge_id or "").strip()
        if not external_knowledge_id:
            raise BadRequestError(
                "外部知识库必须填写外部知识库 ID",
                "errors.knowledge.external_knowledge_id_required",
            )

    is_external = data.provider == "external"
    kb = KnowledgeBase(
        project_id=project_id,
        name=data.name,
        description=data.description or "",
        visibility=data.visibility,
        provider=data.provider,
        external_api_id=data.external_api_id if is_external else None,
        external_knowledge_id=external_knowledge_id,
        embedding_model=None if is_external else data.embedding_model,
        embedding_dim=None if is_external else data.embedding_dim,
        settings=(
            {"retrieval": data.retrieval.model_dump()}
            if is_external
            else {
                "parse_type": data.parse_type,
                "chunk_size": data.chunk_size,
                "chunk_overlap": data.chunk_overlap,
                "retrieval": data.retrieval.model_dump(),
            }
        ),
        created_by=user.id,
    )
    db.add(kb)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError(
            "同名知识库已存在", "errors.knowledge.duplicate_name",
        ) from exc

    if target_ws_ids:
        await _sync_workspace_links(db, kb.id, target_ws_ids)

    await db.commit()
    await db.refresh(kb)
    return _to_info(
        kb, 0, target_ws_ids, can_write=True,
        external_api_name=external_api_name,
    )


async def kb_in_project_scope(db: AsyncSession, kb_id: str, project) -> bool:
    """判断知识库是否落在项目作用域内（项目私有 + 组织公开）。"""
    from app.services.project_scope import kb_scope_clause

    hit = await db.scalar(
        select(KnowledgeBase.id).where(
            KnowledgeBase.id == kb_id,
            not_deleted(KnowledgeBase),
            kb_scope_clause(project),
        )
    )
    return hit is not None


async def list_kbs(
    db: AsyncSession, user: User,
    project=None,
) -> list[KnowledgeBaseListItem]:
    from app.services.project_scope import kb_scope_clause

    visible_ids = await permissions.list_visible_kb_ids(db, user)

    query = select(KnowledgeBase).where(not_deleted(KnowledgeBase))
    if project is not None:
        query = query.where(kb_scope_clause(project))
    if visible_ids is not None:
        if not visible_ids:
            return []
        query = query.where(KnowledgeBase.id.in_(visible_ids))
    query = query.order_by(KnowledgeBase.created_at.desc())

    result = await db.execute(query)
    items: list[KnowledgeBaseListItem] = []
    for kb in result.scalars().all():
        count = await _document_count(db, kb.id)
        ws_ids = await _workspace_ids(db, kb.id) if kb.visibility == "workspaces" else []
        can_write = await permissions.can_write_kb(db, kb, user)
        items.append(_to_list_item(kb, count, ws_ids, can_write))
    return items


async def get_kb(
    db: AsyncSession, kb_id: str, user: User,
) -> KnowledgeBaseInfo:
    kb = await permissions.require_read(db, kb_id, user)
    count = await _document_count(db, kb.id)
    ws_ids = await _workspace_ids(db, kb.id) if kb.visibility == "workspaces" else []
    can_write = await permissions.can_write_kb(db, kb, user)
    return _to_info(
        kb, count, ws_ids, can_write,
        external_api_name=await _external_api_name(db, kb),
    )


async def update_kb(
    db: AsyncSession,
    kb_id: str,
    user: User,
    data: KnowledgeBaseUpdate,
) -> KnowledgeBaseInfo:
    kb = await permissions.require_write(db, kb_id, user)

    # 外部知识库：embedding / 分段配置不适用，拒绝修改（也避免误触发全库重嵌）
    if kb.provider == "external":
        local_only_fields = {
            "embedding_model", "embedding_dim",
            "parse_type", "chunk_size", "chunk_overlap",
        }
        if local_only_fields & data.model_fields_set:
            raise BadRequestError(
                "外部知识库不支持修改嵌入模型或分段配置",
                "errors.knowledge.external_kb_local_fields_forbidden",
            )

    if data.name is not None:
        kb.name = data.name
    if data.description is not None:
        kb.description = data.description
    if data.visibility is not None:
        kb.visibility = data.visibility

    # embedding 模型切换：仅当字段显式出现在请求体中才处理（区分"未改动"与"置空"）
    embedding_model_changed = (
        "embedding_model" in data.model_fields_set
        and data.embedding_model != kb.embedding_model
    )
    if embedding_model_changed:
        kb.embedding_model = data.embedding_model
        kb.embedding_dim = data.embedding_dim

    # 分段配置变更：写入 settings；任一项改变需重新分段（清空并重嵌全部文档）
    current_parse = chunker.parse_settings(kb.settings)
    new_parse = dict(current_parse)
    if "parse_type" in data.model_fields_set and data.parse_type is not None:
        new_parse["parse_type"] = data.parse_type
    if "chunk_size" in data.model_fields_set and data.chunk_size is not None:
        new_parse["chunk_size"] = data.chunk_size
    if "chunk_overlap" in data.model_fields_set and data.chunk_overlap is not None:
        new_parse["chunk_overlap"] = data.chunk_overlap
    parse_config_changed = new_parse != current_parse
    if parse_config_changed:
        merged = dict(kb.settings or {})
        merged.update(new_parse)
        kb.settings = merged

    # 检索设置变更：写入 settings['retrieval']；不触发重嵌
    if "retrieval" in data.model_fields_set and data.retrieval is not None:
        merged = dict(kb.settings or {})
        merged["retrieval"] = data.retrieval.model_dump()
        kb.settings = merged

    # workspaces 同步：data.workspace_ids 为 None 时不动；否则按传入覆盖
    target_visibility = data.visibility or kb.visibility
    if target_visibility == "workspaces":
        target_ws_ids = (
            await _validate_workspaces(db, data.workspace_ids)
            if data.workspace_ids is not None
            else (await _workspace_ids(db, kb_id))
        )
        if not target_ws_ids:
            raise BadRequestError(
                "工作区可见模式至少选择一个办公室",
                "errors.knowledge.workspaces_required",
            )
        await _sync_workspace_links(db, kb_id, target_ws_ids)
    else:
        # 切到非 workspaces：清空全部 link
        await _sync_workspace_links(db, kb_id, [])

    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError(
            "同名知识库已存在", "errors.knowledge.duplicate_name",
        ) from exc
    await db.commit()
    await db.refresh(kb)

    # 模型切换或分段配置变更：清空并重新嵌入知识库下全部文档
    if embedding_model_changed or parse_config_changed:
        await document_service.reembed_kb_documents(db, kb_id)

    ws_ids = await _workspace_ids(db, kb_id) if kb.visibility == "workspaces" else []
    can_write = await permissions.can_write_kb(db, kb, user)
    return _to_info(
        kb, await _document_count(db, kb.id), ws_ids, can_write,
        external_api_name=await _external_api_name(db, kb),
    )


async def delete_kb(db: AsyncSession, kb_id: str, user: User) -> None:
    kb = await permissions.require_write(db, kb_id, user)
    kb.soft_delete()
    # 级联软删除文档（chunks 保持，搜索通过 document.deleted_at 过滤）
    await db.execute(
        KnowledgeDocument.__table__.update()
        .where(
            KnowledgeDocument.kb_id == kb_id,
            KnowledgeDocument.deleted_at.is_(None),
        )
        .values(deleted_at=func.now())
    )
    # 软删除 workspace 关联
    await _sync_workspace_links(db, kb_id, [])
    await db.commit()


async def require_kb_for_read(
    db: AsyncSession, kb_id: str, user: User,
) -> KnowledgeBase:
    """供 document_service / search 复用的薄包装。"""
    return await permissions.require_read(db, kb_id, user)


async def require_kb_for_write(
    db: AsyncSession, kb_id: str, user: User,
) -> KnowledgeBase:
    return await permissions.require_write(db, kb_id, user)


async def _sync_agent_links(
    db: AsyncSession, instance_id: str, target_kb_ids: list[str],
) -> None:
    """同步 instance 的 KB 关联至 target_kb_ids（差集 soft-delete，新增 insert）。"""
    existing = await db.execute(
        select(KnowledgeBaseAgent).where(
            KnowledgeBaseAgent.instance_id == instance_id,
            not_deleted(KnowledgeBaseAgent),
        )
    )
    existing_map = {row.kb_id: row for row in existing.scalars().all()}
    target = set(target_kb_ids)
    for kb_id, row in existing_map.items():
        if kb_id not in target:
            row.soft_delete()
    for kb_id in target - set(existing_map.keys()):
        db.add(KnowledgeBaseAgent(kb_id=kb_id, instance_id=instance_id))


async def list_agent_kbs(
    db: AsyncSession, instance_id: str, user: User,
) -> list[KnowledgeBaseListItem]:
    """列出指定 AI员工已关联的知识库。"""
    linked = await db.execute(
        select(KnowledgeBaseAgent.kb_id).where(
            KnowledgeBaseAgent.instance_id == instance_id,
            not_deleted(KnowledgeBaseAgent),
        )
    )
    kb_ids = [row[0] for row in linked.all()]
    if not kb_ids:
        return []
    result = await db.execute(
        select(KnowledgeBase).where(
            KnowledgeBase.id.in_(kb_ids),
            not_deleted(KnowledgeBase),
        ).order_by(KnowledgeBase.created_at.desc())
    )
    kbs = list(result.scalars().all())
    # 外部 KB 无本地文档记录，文档数从 Dify 上游拉取（失败回退 0）
    external_counts = await _external_doc_counts(db, kbs)
    items: list[KnowledgeBaseListItem] = []
    for kb in kbs:
        count = (
            external_counts.get(kb.id, 0)
            if kb.provider == "external"
            else await _document_count(db, kb.id)
        )
        ws_ids = (
            await _workspace_ids(db, kb.id)
            if kb.visibility == "workspaces" else []
        )
        can_write = await permissions.can_write_kb(db, kb, user)
        items.append(_to_list_item(kb, count, ws_ids, can_write))
    return items


async def set_agent_links(
    db: AsyncSession, instance_id: str, kb_ids: list[str], user: User,
) -> None:
    """全量设置 AI员工的知识库关联。

    守卫：
    - instance 必须存在且未软删；
    - 发起方 user 必须对每个待关联 KB 拥有读权限，不能把自己看不到的库授权给 AI员工；
    - KB 必须与 instance 属于同一组织。
    """
    instance = (
        await db.execute(
            select(Instance).where(
                Instance.id == instance_id,
                not_deleted(Instance),
            )
        )
    ).scalar_one_or_none()
    if instance is None:
        raise NotFoundError("AI员工不存在", "errors.instance.not_found")

    unique = list({kid for kid in kb_ids if kid})
    for kid in unique:
        # require_read 内部：KB 不存在抛 NotFoundError，无读权限抛 ForbiddenError
        kb = await permissions.require_read(db, kid, user)
        if kb.visibility == "private" and kb.created_by != instance.created_by:
            raise ForbiddenError(
                "私人知识库只能关联到自己创建的 AI员工",
                "errors.knowledge.private_kb_owner_mismatch",
            )
    await _sync_agent_links(db, instance_id, unique)
    # 关联的知识库是能力画像的输入，改了就得让分诊链路重算
    from app.services.triage import capability_profile
    await capability_profile.mark_stale(db, instance_id)
    await db.commit()
