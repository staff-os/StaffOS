"""外部知识库 API 连接 CRUD — 全站级配置，遵循 Dify 外部知识库规范。

权限模型：登录用户可创建/查看（api_key 脱敏），更新/删除限创建者 + 平台管理员。
api_key 用 AES-256-GCM 加密存储，明文不出库。
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from app.core.security import decrypt_sensitive, encrypt_sensitive
from app.models.base import not_deleted
from app.models.knowledge import ExternalKnowledgeApi, KnowledgeBase
from app.models.user import User
from app.schemas.knowledge import (
    DifyDatasetImportRequest,
    ExternalKnowledgeApiCreate,
    ExternalKnowledgeApiInfo,
    ExternalKnowledgeApiUpdate,
    KnowledgeBaseInfo,
    RetrievalConfig,
)
from app.services.knowledge.permissions import _is_admin

# ── helpers ──────────────────────────────────────────────

def _mask_key(key: str) -> str:
    """脱敏展示：保留首尾各 4 位，中间以 **** 代替；短 key 全掩。"""
    if len(key) > 8:
        return f"{key[:4]}****{key[-4:]}"
    return "****"


def _masked_from_encrypted(encrypted: str) -> str:
    """解密后脱敏；解密失败（如 ENCRYPTION_KEY 变更）时回退全掩。"""
    try:
        return _mask_key(decrypt_sensitive(encrypted))
    except Exception:
        return "****"


def _normalize_endpoint(endpoint: str) -> str:
    """校验并规整 endpoint：必须 http(s):// 前缀，strip 尾部 /（不含 /retrieval 尾缀）。"""
    normalized = (endpoint or "").strip().rstrip("/")
    if not normalized.startswith(("http://", "https://")):
        raise BadRequestError(
            "API Endpoint 必须以 http:// 或 https:// 开头",
            "errors.knowledge.external_endpoint_invalid",
        )
    return normalized


async def _can_write_api(
    db: AsyncSession, api: ExternalKnowledgeApi, user: User,
) -> bool:
    if api.created_by == user.id:
        return True
    return await _is_admin(user)


async def _require_write(
    db: AsyncSession, api: ExternalKnowledgeApi, user: User,
) -> None:
    if not await _can_write_api(db, api, user):
        raise ForbiddenError(
            "无权修改该外部知识库 API 连接",
            "errors.knowledge.external_api_write_denied",
        )


async def _load_api(
    db: AsyncSession, api_id: str,
) -> ExternalKnowledgeApi:
    result = await db.execute(
        select(ExternalKnowledgeApi).where(
            ExternalKnowledgeApi.id == api_id,
            not_deleted(ExternalKnowledgeApi),
        )
    )
    api = result.scalar_one_or_none()
    if api is None:
        raise NotFoundError(
            "外部知识库 API 连接不存在",
            "errors.knowledge.external_api_not_found",
        )
    return api


async def _kb_ref_count(db: AsyncSession, api_id: str) -> int:
    """引用该连接的未删除外部知识库数量。"""
    result = await db.execute(
        select(func.count(KnowledgeBase.id)).where(
            KnowledgeBase.external_api_id == api_id,
            not_deleted(KnowledgeBase),
        )
    )
    return int(result.scalar_one() or 0)


def _to_info(
    api: ExternalKnowledgeApi, kb_count: int, can_write: bool,
) -> ExternalKnowledgeApiInfo:
    return ExternalKnowledgeApiInfo(
        id=api.id,
        name=api.name,
        endpoint=api.endpoint,
        api_key_masked=_masked_from_encrypted(api.api_key_encrypted),
        adapter_type=api.adapter_type,
        kb_count=kb_count,
        created_by=api.created_by,
        can_write=can_write,
        created_at=api.created_at,
        updated_at=api.updated_at,
    )


# ── public API ───────────────────────────────────────────

async def create_api(
    db: AsyncSession,
    user: User,
    data: ExternalKnowledgeApiCreate,
) -> ExternalKnowledgeApiInfo:
    api = ExternalKnowledgeApi(
        name=data.name,
        endpoint=_normalize_endpoint(data.endpoint),
        api_key_encrypted=encrypt_sensitive(data.api_key),
        adapter_type=data.adapter_type,
        created_by=user.id,
    )
    db.add(api)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError(
            "同名外部知识库 API 连接已存在",
            "errors.knowledge.duplicate_external_api_name",
        ) from exc
    await db.commit()
    await db.refresh(api)
    return _to_info(api, 0, can_write=True)


async def list_apis(
    db: AsyncSession, user: User,
) -> list[ExternalKnowledgeApiInfo]:
    result = await db.execute(
        select(ExternalKnowledgeApi).where(
            not_deleted(ExternalKnowledgeApi),
        ).order_by(ExternalKnowledgeApi.created_at.desc())
    )
    apis = result.scalars().all()
    if not apis:
        return []

    # 一次聚合查询取全部引用计数，避免逐条 count
    counts_result = await db.execute(
        select(
            KnowledgeBase.external_api_id,
            func.count(KnowledgeBase.id),
        ).where(
            KnowledgeBase.external_api_id.in_([a.id for a in apis]),
            not_deleted(KnowledgeBase),
        ).group_by(KnowledgeBase.external_api_id)
    )
    counts = {row[0]: int(row[1]) for row in counts_result.all()}

    is_admin = await _is_admin(user)
    return [
        _to_info(
            api,
            counts.get(api.id, 0),
            can_write=is_admin or api.created_by == user.id,
        )
        for api in apis
    ]


async def get_api(
    db: AsyncSession, api_id: str, user: User,
) -> ExternalKnowledgeApiInfo:
    api = await _load_api(db, api_id)
    kb_count = await _kb_ref_count(db, api_id)
    return _to_info(api, kb_count, await _can_write_api(db, api, user))


async def update_api(
    db: AsyncSession,
    api_id: str,
    user: User,
    data: ExternalKnowledgeApiUpdate,
) -> ExternalKnowledgeApiInfo:
    api = await _load_api(db, api_id)
    await _require_write(db, api, user)

    if data.name is not None:
        api.name = data.name
    if data.endpoint is not None:
        api.endpoint = _normalize_endpoint(data.endpoint)
    # None 或空串 = 保留原 key（前端编辑表单留空表示不改）
    if data.api_key:
        api.api_key_encrypted = encrypt_sensitive(data.api_key)
    # adapter_type 创建后不可改（两种类型 endpoint 语义不同）
    if data.adapter_type is not None and data.adapter_type != api.adapter_type:
        raise BadRequestError(
            "适配器类型创建后不可修改",
            "errors.knowledge.adapter_type_immutable",
        )

    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError(
            "同名外部知识库 API 连接已存在",
            "errors.knowledge.duplicate_external_api_name",
        ) from exc
    await db.commit()
    await db.refresh(api)
    kb_count = await _kb_ref_count(db, api_id)
    return _to_info(api, kb_count, can_write=True)


async def delete_api(
    db: AsyncSession, api_id: str, user: User,
) -> None:
    api = await _load_api(db, api_id)
    await _require_write(db, api, user)
    if await _kb_ref_count(db, api_id) > 0:
        raise ConflictError(
            "该连接仍被外部知识库引用，无法删除",
            "errors.knowledge.external_api_in_use",
        )
    api.soft_delete()
    await db.commit()


async def require_api(
    db: AsyncSession, api_id: str,
) -> ExternalKnowledgeApi:
    """创建外部知识库时校验连接存在。"""
    return await _load_api(db, api_id)


async def import_datasets(
    db: AsyncSession,
    user: User,
    api_id: str,
    data: DifyDatasetImportRequest,
) -> list[KnowledgeBaseInfo]:
    """从 Dify 批量导入知识库为本地 KnowledgeBase 记录。

    每个数据集创建一条 provider='external' 的 KB，
    external_api_id 指向该 Dify 连接，external_knowledge_id 为 Dify dataset_id。
    已导入的数据集（同 api_id + dataset_id 且未软删）跳过。
    """
    api = await _load_api(db, api_id)
    await _require_write(db, api, user)

    existing_result = await db.execute(
        select(KnowledgeBase.external_knowledge_id).where(
            KnowledgeBase.external_api_id == api_id,
            not_deleted(KnowledgeBase),
        )
    )
    existing_ids = {row[0] for row in existing_result.all()}

    created: list[KnowledgeBase] = []
    for item in data.datasets:
        if item.dataset_id in existing_ids:
            continue
        kb = KnowledgeBase(
            name=item.name,
            description=item.description or "",
            visibility="private",
            provider="external",
            external_api_id=api_id,
            external_knowledge_id=item.dataset_id,
            embedding_model=None,
            embedding_dim=None,
            settings={"retrieval": RetrievalConfig().model_dump()},
            created_by=user.id,
        )
        db.add(kb)
        created.append(kb)

    if created:
        try:
            await db.flush()
        except IntegrityError as exc:
            await db.rollback()
            raise ConflictError(
                "同名知识库已存在", "errors.knowledge.duplicate_name",
            ) from exc
        await db.commit()
        for kb in created:
            await db.refresh(kb)

    return [
        KnowledgeBaseInfo(
            id=kb.id,
            name=kb.name,
            description=kb.description or "",
            visibility=kb.visibility,  # type: ignore[arg-type]
            workspace_ids=[],
            provider=kb.provider,  # type: ignore[arg-type]
            external_api_id=kb.external_api_id,
            external_api_name=api.name,
            external_knowledge_id=kb.external_knowledge_id,
            embedding_model=None,
            embedding_dim=None,
            parse_type="general",
            chunk_size=500,
            chunk_overlap=0,
            retrieval=RetrievalConfig.from_settings(kb.settings),
            document_count=0,
            created_by=kb.created_by,
            can_write=True,
            created_at=kb.created_at,
            updated_at=kb.updated_at,
        )
        for kb in created
    ]
