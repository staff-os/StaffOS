"""LLM Key management endpoints: model providers, user keys, instance configs."""

import logging
from datetime import datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import hooks
from app.core.deps import _get_current_user_dep, get_db, require_admin
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.security import get_current_user
from app.models.base import not_deleted
from app.models.instance import Instance
from app.models.instance_member import InstanceRole
from app.models.instance_provider_config import InstanceProviderConfig
from app.models.llm_usage_log import LlmUsageLog
from app.models.org_embedding_model import OrgEmbeddingModel
from app.models.org_llm_key import OrgModelProvider
from app.models.org_rerank_model import OrgRerankModel
from app.models.user import User
from app.models.user_llm_key import UserLlmKey
from app.schemas.common import ApiResponse
from app.schemas.llm import (
    AvailableEmbeddingModel,
    AvailableModelProvider,
    AvailableRerankModel,
    InstanceLlmConfigInfo,
    InstanceProviderConfigEntry,
    InstanceProviderConfigUpdate,
    KnowledgeModelTestRequest,
    KnowledgeModelTestResult,
    LlmTestConnectionRequest,
    LlmTestConnectionResult,
    OpenClawConfigResponse,
    OrgDefaultModelSet,
    OrgEmbeddingModelCreate,
    OrgEmbeddingModelInfo,
    OrgEmbeddingModelUpdate,
    OrgModelProviderCreate,
    OrgModelProviderInfo,
    OrgModelProviderUpdate,
    OrgRerankModelCreate,
    OrgRerankModelInfo,
    OrgRerankModelUpdate,
    ProviderModelsResponse,
    UserLlmKeyCreate,
    UserLlmKeyInfo,
)
from app.services import instance_member_service
from app.services.codex_provider import (
    CODEX_CLI_SENTINEL,
    is_codex_provider,
    mask_personal_key,
    normalize_codex_api_key,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _mask_key(key: str, provider: str = "") -> str:
    return mask_personal_key(provider, key)


def _schedule_working_plan_resync() -> None:
    """Working Plan 变更后台重下发。

    实例的 provider 凭证是落盘的，只改数据库不会传导到已经跑着的容器 —— 删掉一个
    供应商后 agent 仍按旧配置往它发请求，LLM Proxy 查不到 key 直接 404。放后台是
    因为要逐个写远端文件并重启运行时，实例多了会把这个管理接口拖到超时。
    """
    import asyncio

    from app.services.llm_config_service import resync_working_plan_instances

    async def _run() -> None:
        try:
            await resync_working_plan_instances()
        except Exception as e:
            logger.error("Working Plan 变更重下发失败: %s", e, exc_info=True)

    asyncio.create_task(_run())


async def _get_live_instance(instance_id: str, db: AsyncSession) -> Instance:
    result = await db.execute(
        select(Instance).where(
            Instance.id == instance_id,
            Instance.deleted_at.is_(None),
        )
    )
    instance = result.scalar_one_or_none()
    if instance is None:
        raise NotFoundError("实例不存在")
    return instance


# ══════════════════════════════════════════════════════════
# Org Model Providers (Admin)
# ══════════════════════════════════════════════════════════

@router.get("/model-providers", response_model=ApiResponse[list[OrgModelProviderInfo]])
async def list_model_providers(
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    result = await db.execute(
        select(OrgModelProvider).where(
            not_deleted(OrgModelProvider),
        ).order_by(OrgModelProvider.created_at)
    )
    keys = result.scalars().all()

    key_ids = [k.id for k in keys]
    usage_map: dict[str, int] = {}
    if key_ids:
        usage_result = await db.execute(
            select(
                LlmUsageLog.system_llm_key_id,
                func.coalesce(func.sum(LlmUsageLog.total_tokens), 0),
            )
            .where(LlmUsageLog.system_llm_key_id.in_(key_ids))
            .group_by(LlmUsageLog.system_llm_key_id)
        )
        for row in usage_result:
            usage_map[row[0]] = int(row[1])

    items = [
        OrgModelProviderInfo(
            id=k.id,
            provider=k.provider,
            label=k.label,
            api_key_masked=_mask_key(k.api_key, k.provider),
            base_url=k.base_url,
            api_type=k.api_type,
            system_token_limit=k.system_token_limit,
            is_active=k.is_active,
            allowed_models=k.allowed_models,
            is_default=k.is_default,
            default_model=k.default_model,
            usage_total_tokens=usage_map.get(k.id, 0),
            created_by=k.created_by,
        )
        for k in keys
    ]
    return ApiResponse(data=items)


@router.post("/model-providers", response_model=ApiResponse[OrgModelProviderInfo])
async def create_model_provider(
    body: OrgModelProviderCreate,
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    if is_codex_provider(body.provider):
        raise BadRequestError("Codex 仅支持个人配置，不支持 Working Plan")

    dup_result = await db.execute(
        select(OrgModelProvider).where(
            OrgModelProvider.provider == body.provider,
            not_deleted(OrgModelProvider),
        )
    )
    if dup_result.scalar_one_or_none():
        raise BadRequestError(
            f"{body.provider} 已配置，请编辑现有配置",
            "errors.model_provider.already_exists",
        )

    user = _auth
    key = OrgModelProvider(
        provider=body.provider,
        label=body.label,
        api_key=body.api_key,
        base_url=body.base_url,
        api_type=body.api_type,
        system_token_limit=body.system_token_limit,
        created_by=user.id,
    )
    db.add(key)
    await db.commit()
    await db.refresh(key)
    logger.info("创建模型供应商: provider=%s", body.provider)
    _schedule_working_plan_resync()
    await hooks.emit("operation_audit", action="model_provider.created", target_type="model_provider", target_id=key.id, actor_id=user.id)
    return ApiResponse(data=OrgModelProviderInfo(
        id=key.id, provider=key.provider, label=key.label,
        api_key_masked=_mask_key(key.api_key, key.provider), base_url=key.base_url,
        api_type=key.api_type,
        system_token_limit=key.system_token_limit,
        is_active=key.is_active, allowed_models=key.allowed_models,
        is_default=key.is_default, default_model=key.default_model,
        created_by=key.created_by,
    ))


@router.patch("/model-providers/{key_id}", response_model=ApiResponse[OrgModelProviderInfo])
async def update_model_provider(
    key_id: str,
    body: OrgModelProviderUpdate,
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    result = await db.execute(
        select(OrgModelProvider).where(
            OrgModelProvider.id == key_id, not_deleted(OrgModelProvider)
        )
    )
    key = result.scalar_one_or_none()
    if key is None:
        raise NotFoundError("模型供应商不存在")
    if is_codex_provider(key.provider):
        raise BadRequestError("Codex 仅支持个人配置，不支持 Working Plan")

    for field, val in body.model_dump(exclude_unset=True).items():
        setattr(key, field, val)
    # 白名单收窄或供应商被禁用后，原默认模型可能已失效，就地撤掉默认标记，
    # 避免工作台 / 智能体拿到一个选不出来的模型。
    if key.is_default and not _default_model_still_valid(key):
        key.is_default = False
        key.default_model = None
    await db.commit()
    await db.refresh(key)
    _schedule_working_plan_resync()
    await hooks.emit("operation_audit", action="model_provider.updated", target_type="model_provider", target_id=key_id, actor_id=_auth.id)
    return ApiResponse(data=OrgModelProviderInfo(
        id=key.id, provider=key.provider, label=key.label,
        api_key_masked=_mask_key(key.api_key, key.provider), base_url=key.base_url,
        api_type=key.api_type,
        system_token_limit=key.system_token_limit,
        is_active=key.is_active, allowed_models=key.allowed_models,
        is_default=key.is_default, default_model=key.default_model,
        created_by=key.created_by,
    ))


@router.delete("/model-providers/{key_id}", response_model=ApiResponse)
async def delete_model_provider(
    key_id: str,
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    result = await db.execute(
        select(OrgModelProvider).where(
            OrgModelProvider.id == key_id, not_deleted(OrgModelProvider)
        )
    )
    key = result.scalar_one_or_none()
    if key is None:
        raise NotFoundError("模型供应商不存在")

    # 默认项被删掉后组织就没有默认模型了，一并清标记，
    # 否则 Partial Unique Index 虽因 deleted_at 放行，读侧仍会命中这条脏数据。
    key.is_default = False
    key.default_model = None
    key.soft_delete()
    await db.commit()
    logger.info("软删除模型供应商: %s", key_id)
    _schedule_working_plan_resync()
    await hooks.emit("operation_audit", action="model_provider.deleted", target_type="model_provider", target_id=key_id, actor_id=_auth.id)
    return ApiResponse(message="已删除")


@router.get("/model-providers/available", response_model=ApiResponse[list[AvailableModelProvider]])
async def list_available_model_providers(
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(_get_current_user_dep()),
):
    result = await db.execute(
        select(OrgModelProvider).where(
            OrgModelProvider.is_active.is_(True),
            not_deleted(OrgModelProvider),
        ).order_by(OrgModelProvider.provider)
    )
    keys = result.scalars().all()
    return ApiResponse(data=[
        AvailableModelProvider(
            id=k.id, provider=k.provider, label=k.label,
            api_key_masked=_mask_key(k.api_key, k.provider), is_active=k.is_active,
            allowed_models=k.allowed_models,
            is_default=k.is_default, default_model=k.default_model,
            api_type=k.api_type, base_url=k.base_url,
            skip_ssl_verify=k.skip_ssl_verify,
        )
        for k in keys
    ])


# ── 组织默认模型 ──────────────────────────────────────────
# 组织级只有 allowed_models 白名单时，成员不主动勾选模型就会得到空的模型列表。
# 默认模型给出一个「就用这个」的答案，在三处生效：新建智能体预置、工作台
# 模型下拉默认选中、平台内部推理（llm_internal.resolve_target）兜底。


def _default_model_still_valid(key: OrgModelProvider) -> bool:
    """默认标记是否仍站得住：供应商启用，且模型没被白名单排除。"""
    if not key.is_active or not key.default_model:
        return False
    allowed = key.allowed_models
    if isinstance(allowed, list) and allowed:
        return key.default_model in allowed
    return True


@router.put("/default-model", response_model=ApiResponse[OrgModelProviderInfo])
async def set_org_default_model(
    body: OrgDefaultModelSet,
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    """把组织默认模型指到某个供应商的某个模型上。组织内至多一条默认。"""
    rows = (await db.execute(
        select(OrgModelProvider).where(
            not_deleted(OrgModelProvider),
        )
    )).scalars().all()

    target = next((k for k in rows if k.provider == body.provider), None)
    if target is None:
        raise NotFoundError("模型供应商不存在")
    if not target.is_active:
        raise BadRequestError(
            f"{body.provider} 已禁用，无法设为默认",
            "errors.model_provider.inactive",
        )
    allowed = target.allowed_models
    if isinstance(allowed, list) and allowed and body.model not in allowed:
        raise BadRequestError(
            f"{body.model} 不在 {body.provider} 的可选模型内",
            "errors.model_provider.model_not_allowed",
        )

    # 必须先清旧默认并 flush，再置新默认：uq_org_llm_keys_default 是普通
    # Partial Unique Index（partial 索引无法声明 DEFERRABLE），Postgres 按语句
    # 逐条校验。少了这次 flush，SQLAlchemy 会把两条 UPDATE 合成 executemany，
    # 顺序不保证，先置新默认就会撞唯一索引。
    changed = False
    for k in rows:
        if k.id != target.id and k.is_default:
            k.is_default = False
            k.default_model = None
            changed = True
    if changed:
        await db.flush()
    target.is_default = True
    target.default_model = body.model
    await db.commit()
    await db.refresh(target)

    logger.info("设置系统默认模型: provider=%s model=%s", body.provider, body.model)
    # 默认项决定实例落盘的 active_model.json（同步时默认供应商排最前），改了要重下发
    _schedule_working_plan_resync()
    await hooks.emit(
        "operation_audit", action="model_provider.default_set",
        target_type="model_provider", target_id=target.id,
        actor_id=_auth.id,
    )
    return ApiResponse(data=OrgModelProviderInfo(
        id=target.id, provider=target.provider, label=target.label,
        api_key_masked=_mask_key(target.api_key, target.provider), base_url=target.base_url,
        api_type=target.api_type,
        system_token_limit=target.system_token_limit,
        is_active=target.is_active, allowed_models=target.allowed_models,
        is_default=target.is_default, default_model=target.default_model,
        created_by=target.created_by,
    ))


@router.delete("/default-model", response_model=ApiResponse)
async def clear_org_default_model(
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    rows = (await db.execute(
        select(OrgModelProvider).where(
            OrgModelProvider.is_default.is_(True),
            not_deleted(OrgModelProvider),
        )
    )).scalars().all()
    for k in rows:
        k.is_default = False
        k.default_model = None
    await db.commit()
    await hooks.emit(
        "operation_audit", action="model_provider.default_cleared",
        target_type="model_provider", target_id="system",
        actor_id=_auth.id,
    )
    return ApiResponse(message="已清除系统默认模型")


# ══════════════════════════════════════════════════════════
# Org Embedding Models (Admin)
# ══════════════════════════════════════════════════════════

def _mask_embedding_key(key: str) -> str:
    """通用 API Key 打码：保留首尾各 4 位。"""
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:4]}{'*' * 6}{key[-4:]}"


def _to_embedding_info(m: OrgEmbeddingModel) -> OrgEmbeddingModelInfo:
    return OrgEmbeddingModelInfo(
        id=m.id, name=m.name, model=m.model,
        base_url=m.base_url, api_key_masked=_mask_embedding_key(m.api_key),
        dimension=m.dimension, is_active=m.is_active,
        skip_ssl_verify=m.skip_ssl_verify, created_by=m.created_by,
    )


# 内置模型的名字都以此开头。整个前缀保留，而不只是当前那两个名字 —— 以后加一档
# 不用回来改校验，也不会有人抢在我们前面把名字占掉。
_BUILTIN_NAME_PREFIX = "builtin-"


def _reject_builtin_model_name(model: str | None) -> None:
    """挡掉占用内置保留名的配置。

    ``_resolve`` 第一档就认这些名字并走进程内实现，让一条同名的远端配置存在，只会
    造出一个「保存成功了但永远不生效」的配置项。
    """
    if model and model.strip().startswith(_BUILTIN_NAME_PREFIX):
        raise BadRequestError(
            f"以「{_BUILTIN_NAME_PREFIX}」开头的名字保留给平台内置模型，请换一个",
            "errors.embedding_model.reserved_name",
        )


async def _get_embedding_model(
    model_id: str, db: AsyncSession,
) -> OrgEmbeddingModel:
    result = await db.execute(
        select(OrgEmbeddingModel).where(
            OrgEmbeddingModel.id == model_id,
            not_deleted(OrgEmbeddingModel),
        )
    )
    m = result.scalar_one_or_none()
    if m is None:
        raise NotFoundError("Embedding 模型不存在")
    return m


@router.get(
    "/embedding-models",
    response_model=ApiResponse[list[OrgEmbeddingModelInfo]],
)
async def list_embedding_models(
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    result = await db.execute(
        select(OrgEmbeddingModel).where(
            not_deleted(OrgEmbeddingModel),
        ).order_by(OrgEmbeddingModel.created_at)
    )
    return ApiResponse(data=[_to_embedding_info(m) for m in result.scalars().all()])


@router.get(
    "/embedding-models/available",
    response_model=ApiResponse[list[AvailableEmbeddingModel]],
)
async def list_available_embedding_models(
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(_get_current_user_dep()),
):
    """供 KB 创建表单下拉使用：只返回 active 配置，不含密钥。

    内置模型排在最前，且**只有一条**：它不需要任何配置，是「一个模型都没配」时知识库
    仍然能用向量检索的唯一原因。平台内部其实分两档（语义模型 + 词面兜底），但那是部署
    状态不是用户的选择 —— 展示成两个都叫「内置」的选项只会制造困惑，所以这里只给
    ``default_model()`` 那一条，统一叫 ``PUBLIC_LABEL``。

    ``id`` 与 ``model`` 借用真实模型名（不是 ``PUBLIC_LABEL``）：知识库要按它落库并
    长期钉住那一档，否则权重状态一变，同一个库里就会混进两种维度的向量。
    """
    from app.services.knowledge import local_embedding

    result = await db.execute(
        select(OrgEmbeddingModel).where(
            OrgEmbeddingModel.is_active.is_(True),
            not_deleted(OrgEmbeddingModel),
        ).order_by(OrgEmbeddingModel.name)
    )
    current = local_embedding.default_model()
    builtin = [AvailableEmbeddingModel(
        id=current.name,
        name=local_embedding.PUBLIC_LABEL,
        model=current.name,
        dimension=current.dim,
    )]
    return ApiResponse(data=[*builtin, *[
        AvailableEmbeddingModel(
            id=m.id, name=m.name, model=m.model, dimension=m.dimension,
        )
        for m in result.scalars().all()
    ]])


@router.post(
    "/embedding-models",
    response_model=ApiResponse[OrgEmbeddingModelInfo],
)
async def create_embedding_model(
    body: OrgEmbeddingModelCreate,
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    dup = await db.execute(
        select(OrgEmbeddingModel).where(
            OrgEmbeddingModel.name == body.name,
            not_deleted(OrgEmbeddingModel),
        )
    )
    if dup.scalar_one_or_none():
        raise BadRequestError(
            f"Embedding 模型「{body.name}」已存在",
            "errors.embedding_model.already_exists",
        )
    _reject_builtin_model_name(body.model)
    user = _auth
    m = OrgEmbeddingModel(
        name=body.name,
        model=body.model,
        base_url=body.base_url,
        api_key=body.api_key,
        dimension=body.dimension,
        skip_ssl_verify=body.skip_ssl_verify,
        created_by=user.id,
    )
    db.add(m)
    await db.commit()
    await db.refresh(m)
    logger.info("创建 embedding 模型: name=%s", body.name)
    await hooks.emit(
        "operation_audit", action="embedding_model.created",
        target_type="embedding_model", target_id=m.id,
        actor_id=user.id,
    )
    return ApiResponse(data=_to_embedding_info(m))


@router.patch(
    "/embedding-models/{model_id}",
    response_model=ApiResponse[OrgEmbeddingModelInfo],
)
async def update_embedding_model(
    model_id: str,
    body: OrgEmbeddingModelUpdate,
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    m = await _get_embedding_model(model_id, db)
    updates = body.model_dump(exclude_unset=True)
    _reject_builtin_model_name(updates.get("model"))
    new_name = updates.get("name")
    if new_name and new_name != m.name:
        dup = await db.execute(
            select(OrgEmbeddingModel).where(
                    OrgEmbeddingModel.name == new_name,
                OrgEmbeddingModel.id != model_id,
                not_deleted(OrgEmbeddingModel),
            )
        )
        if dup.scalar_one_or_none():
            raise BadRequestError(
                f"Embedding 模型「{new_name}」已存在",
                "errors.embedding_model.already_exists",
            )
    for field, val in updates.items():
        # api_key 传空字符串视为不修改
        if field == "api_key" and not val:
            continue
        setattr(m, field, val)
    await db.commit()
    await db.refresh(m)
    await hooks.emit(
        "operation_audit", action="embedding_model.updated",
        target_type="embedding_model", target_id=model_id,
        actor_id=_auth.id,
    )
    return ApiResponse(data=_to_embedding_info(m))


@router.delete(
    "/embedding-models/{model_id}",
    response_model=ApiResponse,
)
async def delete_embedding_model(
    model_id: str,
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    m = await _get_embedding_model(model_id, db)
    m.soft_delete()
    await db.commit()
    logger.info("软删除 embedding 模型: %s", model_id)
    await hooks.emit(
        "operation_audit", action="embedding_model.deleted",
        target_type="embedding_model", target_id=model_id,
        actor_id=_auth.id,
    )
    return ApiResponse(message="已删除")


@router.post(
    "/embedding-models/test",
    response_model=ApiResponse[KnowledgeModelTestResult],
)
async def test_embedding_model(
    body: KnowledgeModelTestRequest,
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    """测试 embedding 模型端点连通性。api_key 留空且传 model_id 时用已存密钥。"""
    from app.services.knowledge import embedding

    api_key = body.api_key or ""
    if not api_key and body.model_id:
        m = await _get_embedding_model(body.model_id, db)
        api_key = m.api_key
    result = await embedding.test_connection(
        body.base_url, api_key, body.model, body.skip_ssl_verify,
    )
    return ApiResponse(data=KnowledgeModelTestResult(**result))


# ══════════════════════════════════════════════════════════
# Org Rerank Models (Admin)
# ══════════════════════════════════════════════════════════

def _to_rerank_info(m: OrgRerankModel) -> OrgRerankModelInfo:
    return OrgRerankModelInfo(
        id=m.id, name=m.name, model=m.model,
        base_url=m.base_url, api_key_masked=_mask_embedding_key(m.api_key),
        is_active=m.is_active, skip_ssl_verify=m.skip_ssl_verify,
        created_by=m.created_by,
    )


async def _get_rerank_model(
    model_id: str, db: AsyncSession,
) -> OrgRerankModel:
    result = await db.execute(
        select(OrgRerankModel).where(
            OrgRerankModel.id == model_id,
            not_deleted(OrgRerankModel),
        )
    )
    m = result.scalar_one_or_none()
    if m is None:
        raise NotFoundError("Rerank 模型不存在")
    return m


@router.get(
    "/rerank-models",
    response_model=ApiResponse[list[OrgRerankModelInfo]],
)
async def list_rerank_models(
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    result = await db.execute(
        select(OrgRerankModel).where(
            not_deleted(OrgRerankModel),
        ).order_by(OrgRerankModel.created_at)
    )
    return ApiResponse(data=[_to_rerank_info(m) for m in result.scalars().all()])


@router.get(
    "/rerank-models/available",
    response_model=ApiResponse[list[AvailableRerankModel]],
)
async def list_available_rerank_models(
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(_get_current_user_dep()),
):
    """供检索测试页下拉使用：只返回 active 配置，不含密钥。"""
    result = await db.execute(
        select(OrgRerankModel).where(
            OrgRerankModel.is_active.is_(True),
            not_deleted(OrgRerankModel),
        ).order_by(OrgRerankModel.name)
    )
    return ApiResponse(data=[
        AvailableRerankModel(id=m.id, name=m.name, model=m.model)
        for m in result.scalars().all()
    ])


@router.post(
    "/rerank-models",
    response_model=ApiResponse[OrgRerankModelInfo],
)
async def create_rerank_model(
    body: OrgRerankModelCreate,
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    dup = await db.execute(
        select(OrgRerankModel).where(
            OrgRerankModel.name == body.name,
            not_deleted(OrgRerankModel),
        )
    )
    if dup.scalar_one_or_none():
        raise BadRequestError(
            f"Rerank 模型「{body.name}」已存在",
            "errors.rerank_model.already_exists",
        )
    user = _auth
    m = OrgRerankModel(
        name=body.name,
        model=body.model,
        base_url=body.base_url,
        api_key=body.api_key,
        skip_ssl_verify=body.skip_ssl_verify,
        created_by=user.id,
    )
    db.add(m)
    await db.commit()
    await db.refresh(m)
    logger.info("创建 rerank 模型: name=%s", body.name)
    await hooks.emit(
        "operation_audit", action="rerank_model.created",
        target_type="rerank_model", target_id=m.id,
        actor_id=user.id,
    )
    return ApiResponse(data=_to_rerank_info(m))


@router.patch(
    "/rerank-models/{model_id}",
    response_model=ApiResponse[OrgRerankModelInfo],
)
async def update_rerank_model(
    model_id: str,
    body: OrgRerankModelUpdate,
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    m = await _get_rerank_model(model_id, db)
    updates = body.model_dump(exclude_unset=True)
    new_name = updates.get("name")
    if new_name and new_name != m.name:
        dup = await db.execute(
            select(OrgRerankModel).where(
                    OrgRerankModel.name == new_name,
                OrgRerankModel.id != model_id,
                not_deleted(OrgRerankModel),
            )
        )
        if dup.scalar_one_or_none():
            raise BadRequestError(
                f"Rerank 模型「{new_name}」已存在",
                "errors.rerank_model.already_exists",
            )
    for field, val in updates.items():
        # api_key 传空字符串视为不修改
        if field == "api_key" and not val:
            continue
        setattr(m, field, val)
    await db.commit()
    await db.refresh(m)
    await hooks.emit(
        "operation_audit", action="rerank_model.updated",
        target_type="rerank_model", target_id=model_id,
        actor_id=_auth.id,
    )
    return ApiResponse(data=_to_rerank_info(m))


@router.delete(
    "/rerank-models/{model_id}",
    response_model=ApiResponse,
)
async def delete_rerank_model(
    model_id: str,
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    m = await _get_rerank_model(model_id, db)
    m.soft_delete()
    await db.commit()
    logger.info("软删除 rerank 模型: %s", model_id)
    await hooks.emit(
        "operation_audit", action="rerank_model.deleted",
        target_type="rerank_model", target_id=model_id,
        actor_id=_auth.id,
    )
    return ApiResponse(message="已删除")


@router.post(
    "/rerank-models/test",
    response_model=ApiResponse[KnowledgeModelTestResult],
)
async def test_rerank_model(
    body: KnowledgeModelTestRequest,
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    """测试 rerank 模型端点连通性。api_key 留空且传 model_id 时用已存密钥。"""
    from app.services.knowledge import rerank

    api_key = body.api_key or ""
    if not api_key and body.model_id:
        m = await _get_rerank_model(body.model_id, db)
        api_key = m.api_key
    result = await rerank.test_connection(
        body.base_url, api_key, body.model, body.skip_ssl_verify,
    )
    return ApiResponse(data=KnowledgeModelTestResult(**result))


# backward-compat aliases for old routes
@router.get("/llm-keys", response_model=ApiResponse[list[OrgModelProviderInfo]], include_in_schema=False)
async def list_org_llm_keys(db: AsyncSession = Depends(get_db), _auth: tuple = Depends(require_admin)):
    return await list_model_providers(db, _auth)


@router.post("/llm-keys", response_model=ApiResponse[OrgModelProviderInfo], include_in_schema=False)
async def create_org_llm_key(body: OrgModelProviderCreate, db: AsyncSession = Depends(get_db), _auth: tuple = Depends(require_admin)):
    return await create_model_provider(body, db, _auth)


@router.patch("/llm-keys/{key_id}", response_model=ApiResponse[OrgModelProviderInfo], include_in_schema=False)
async def update_org_llm_key(key_id: str, body: OrgModelProviderUpdate, db: AsyncSession = Depends(get_db), _auth: tuple = Depends(require_admin)):
    return await update_model_provider(key_id, body, db, _auth)


@router.delete("/llm-keys/{key_id}", response_model=ApiResponse, include_in_schema=False)
async def delete_org_llm_key(key_id: str, db: AsyncSession = Depends(get_db), _auth: tuple = Depends(require_admin)):
    return await delete_model_provider(key_id, db, _auth)


@router.get("/available-llm-keys", response_model=ApiResponse[list[AvailableModelProvider]], include_in_schema=False)
async def list_available_llm_keys(db: AsyncSession = Depends(get_db), _auth: tuple = Depends(_get_current_user_dep())):
    return await list_available_model_providers(db, _auth)


# ══════════════════════════════════════════════════════════
# User LLM Keys (Portal - personal keys)
# ══════════════════════════════════════════════════════════

@router.get("/users/me/llm-keys", response_model=ApiResponse[list[UserLlmKeyInfo]])
async def list_user_llm_keys(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(UserLlmKey).where(
            UserLlmKey.user_id == current_user.id,
            not_deleted(UserLlmKey),
        ).order_by(UserLlmKey.provider)
    )
    keys = result.scalars().all()
    return ApiResponse(data=[
        UserLlmKeyInfo(
            id=k.id, provider=k.provider,
            api_key_masked=_mask_key(k.api_key, k.provider), base_url=k.base_url,
            api_type=k.api_type, is_active=k.is_active,
        )
        for k in keys
    ])


@router.post("/users/me/llm-keys", response_model=ApiResponse[UserLlmKeyInfo])
async def upsert_user_llm_key(
    body: UserLlmKeyCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Upsert: create or update personal key by provider.

    个人 Key 入口已随统一宿主下线，只剩 codex 一条例外——它的 api_key 是本地
    CLI 的哨兵值（``__CODEX_CLI__``），不是真凭据，也就没有「同容器互相覆盖」
    的问题。存量 Key 仍可读可删，不然已经在用的智能体会当场断掉。
    见 docs/统一宿主承载全部智能体方案.md §2.3。
    """
    if not is_codex_provider(body.provider):
        raise BadRequestError(
            "个人 Key 入口已下线，请让管理员在管理端「模型」里配置团队 Key",
            "errors.llm.personal_key_retired",
        )
    result = await db.execute(
        select(UserLlmKey).where(
            UserLlmKey.user_id == current_user.id,
            UserLlmKey.provider == body.provider,
            not_deleted(UserLlmKey),
        )
    )
    key = result.scalar_one_or_none()
    normalized_api_key = normalize_codex_api_key(body.api_key) if is_codex_provider(body.provider) else body.api_key
    if key is None:
        if not normalized_api_key:
            raise BadRequestError("新建 Key 时 api_key 不能为空", "errors.llm.api_key_required")
        key = UserLlmKey(
            user_id=current_user.id,
            provider=body.provider,
            api_key=normalized_api_key,
            base_url=body.base_url,
            api_type=body.api_type,
        )
        db.add(key)
    else:
        if is_codex_provider(body.provider):
            key.api_key = normalize_codex_api_key(body.api_key)
        elif body.api_key is not None:
            key.api_key = body.api_key
        key.base_url = body.base_url
        key.api_type = body.api_type
    await db.commit()
    await db.refresh(key)
    return ApiResponse(data=UserLlmKeyInfo(
        id=key.id, provider=key.provider,
        api_key_masked=_mask_key(key.api_key, key.provider), base_url=key.base_url,
        api_type=key.api_type, is_active=key.is_active,
    ))


@router.delete("/users/me/llm-keys/{provider}", response_model=ApiResponse)
async def delete_user_llm_key(
    provider: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(UserLlmKey).where(
            UserLlmKey.user_id == current_user.id,
            UserLlmKey.provider == provider,
            not_deleted(UserLlmKey),
        )
    )
    key = result.scalar_one_or_none()
    if key is None:
        raise NotFoundError(f"未找到 {provider} 的个人 Key")

    key.soft_delete()
    await db.commit()
    return ApiResponse(message="已删除")


# ══════════════════════════════════════════════════════════
# Provider Model Catalog
# ══════════════════════════════════════════════════════════

@router.get("/llm/providers/{provider}/models", response_model=ApiResponse[ProviderModelsResponse])
async def list_provider_models(
    provider: str,
    api_key: str | None = Query(None),
    base_url: str | None = Query(None),
    api_type: str | None = Query(None),
    skip_ssl_verify: bool | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.model_catalog_service import fetch_provider_models

    if is_codex_provider(provider):
        models = await fetch_provider_models(provider, CODEX_CLI_SENTINEL)
        return ApiResponse(data=ProviderModelsResponse(provider=provider, models=models))

    resolved_key = api_key
    resolved_base_url = base_url
    resolved_api_type = api_type
    resolved_skip_ssl = skip_ssl_verify
    if not resolved_key:
        pk_result = await db.execute(
            select(UserLlmKey).where(
                UserLlmKey.user_id == current_user.id,
                UserLlmKey.provider == provider,
                not_deleted(UserLlmKey),
            ).limit(1)
        )
        personal_key = pk_result.scalar_one_or_none()
        if personal_key:
            resolved_key = personal_key.api_key
            if not resolved_base_url:
                resolved_base_url = personal_key.base_url
            if not resolved_api_type:
                resolved_api_type = personal_key.api_type
            if resolved_skip_ssl is None:
                resolved_skip_ssl = personal_key.skip_ssl_verify

    if not resolved_key:
        result = await db.execute(
            select(OrgModelProvider).where(
                OrgModelProvider.provider == provider,
                OrgModelProvider.is_active.is_(True),
                not_deleted(OrgModelProvider),
            ).limit(1)
        )
        sys_key = result.scalar_one_or_none()
        if sys_key:
            resolved_key = sys_key.api_key
            if not resolved_base_url:
                resolved_base_url = sys_key.base_url
            if not resolved_api_type:
                resolved_api_type = sys_key.api_type
            if resolved_skip_ssl is None:
                resolved_skip_ssl = sys_key.skip_ssl_verify

    if not resolved_key:
        raise BadRequestError(
            f"无可用的 {provider} Key，请先配置个人 Key 或 Working Plan",
            "errors.llm.provider_key_missing",
        )

    try:
        models = await fetch_provider_models(
            provider, resolved_key, base_url=resolved_base_url, api_type=resolved_api_type,
            skip_ssl_verify=bool(resolved_skip_ssl),
        )
    except ValueError as e:
        raise BadRequestError(str(e), "errors.llm.model_fetch_failed")
    return ApiResponse(data=ProviderModelsResponse(provider=provider, models=models))


async def _test_via_proxy(
    proxy_url: str,
    provider: str,
    api_key: str,
    model: str | None,
    *,
    base_url: str | None = None,
    api_type: str | None = None,
    skip_ssl_verify: bool = False,
):
    """Route test connection through the LLM Proxy's /internal/test-connection endpoint."""
    import httpx

    from app.services.model_catalog_service import ChatTestResult

    payload = {
        "provider": provider,
        "api_key": api_key,
        "model": model or "",
        "base_url": base_url,
        "api_type": api_type,
        "skip_ssl_verify": skip_ssl_verify,
    }
    try:
        async with httpx.AsyncClient(verify=False, timeout=httpx.Timeout(45, connect=10)) as client:
            resp = await client.post(f"{proxy_url}/internal/test-connection", json=payload)
            data = resp.json()
        return ChatTestResult(
            ok=data.get("ok", False),
            model=data.get("model", model or ""),
            message=data.get("message", ""),
            latency_ms=data.get("latency_ms", 0),
            error_detail=data.get("error_detail"),
        )
    except Exception as e:
        logger.warning("LLM Proxy test-connection 调用失败，fallback 到直连: %s", e)
        from app.services.model_catalog_service import test_provider_chat_completion
        return await test_provider_chat_completion(
            provider, api_key, model,
            base_url=base_url, api_type=api_type,
            skip_ssl_verify=skip_ssl_verify,
        )


@router.post("/llm/test-connection", response_model=ApiResponse[LlmTestConnectionResult])
async def test_llm_connection(
    body: LlmTestConnectionRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.core.config import settings
    from app.services.model_catalog_service import test_provider_chat_completion

    resolved_key = body.api_key
    resolved_base_url = body.base_url
    resolved_api_type = body.api_type

    if not resolved_key:
        result = await db.execute(
            select(OrgModelProvider).where(
                OrgModelProvider.provider == body.provider,
                OrgModelProvider.is_active.is_(True),
                not_deleted(OrgModelProvider),
            ).limit(1)
        )
        sys_key = result.scalar_one_or_none()
        if sys_key:
            resolved_key = sys_key.api_key
            if not resolved_base_url:
                resolved_base_url = sys_key.base_url
            if not resolved_api_type:
                resolved_api_type = sys_key.api_type

    if not resolved_key:
        pk_result = await db.execute(
            select(UserLlmKey).where(
                UserLlmKey.user_id == current_user.id,
                UserLlmKey.provider == body.provider,
                not_deleted(UserLlmKey),
            ).limit(1)
        )
        personal_key = pk_result.scalar_one_or_none()
        if personal_key:
            resolved_key = personal_key.api_key
            if not resolved_base_url:
                resolved_base_url = personal_key.base_url
            if not resolved_api_type:
                resolved_api_type = personal_key.api_type

    if not resolved_key:
        return ApiResponse(data=LlmTestConnectionResult(
            ok=False, message="无可用 Key，请先填写 API Key",
        ))

    proxy_url = (settings.LLM_PROXY_INTERNAL_URL or settings.LLM_PROXY_URL or "").rstrip("/")
    if proxy_url:
        r = await _test_via_proxy(
            proxy_url, body.provider, resolved_key, body.model,
            base_url=resolved_base_url, api_type=resolved_api_type,
            skip_ssl_verify=body.skip_ssl_verify,
        )
    else:
        r = await test_provider_chat_completion(
            body.provider, resolved_key, body.model,
            base_url=resolved_base_url, api_type=resolved_api_type,
            skip_ssl_verify=body.skip_ssl_verify,
        )
    return ApiResponse(data=LlmTestConnectionResult(
        ok=r.ok,
        message=r.message,
        tested_model=r.model if r.model else None,
        latency_ms=r.latency_ms or None,
        error_detail=r.error_detail,
    ))


# ══════════════════════════════════════════════════════════
# Instance Provider Configs (per-instance)
# ══════════════════════════════════════════════════════════

@router.get("/instances/{instance_id}/provider-configs", response_model=ApiResponse[list[InstanceProviderConfigEntry]])
async def get_instance_provider_configs(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    org_ctx=Depends(_get_current_user_dep()),
):
    _current_user = org_ctx
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.guest, db
    )
    instance = await _get_live_instance(instance_id, db)

    from app.services.llm_config_service import read_instance_llm_configs
    entries = await read_instance_llm_configs(instance, db, current_user.id)
    return ApiResponse(data=[InstanceProviderConfigEntry(**e) for e in entries])


@router.put("/instances/{instance_id}/provider-configs", response_model=ApiResponse)
async def update_instance_provider_configs(
    instance_id: str,
    body: InstanceProviderConfigUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    org_ctx=Depends(_get_current_user_dep()),
):
    _current_user = org_ctx
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    instance = await _get_live_instance(instance_id, db)

    # 个人 Key 入口已下线（§2.3）。但存量绑定不能一刀切拒掉——那些智能体连模型
    # 清单都改不了了。口径：这个实例本来就是个人 Key 的 provider 放行，新增的挡掉。
    stored_result = await db.execute(
        select(InstanceProviderConfig).where(
            InstanceProviderConfig.instance_id == instance.id,
            not_deleted(InstanceProviderConfig),
        )
    )
    grandfathered = {
        ipc.provider for ipc in stored_result.scalars().all()
        if ipc.key_source == "personal"
    }

    for cfg in body.configs:
        if cfg.key_source != "personal":
            continue
        codex = is_codex_provider(cfg.provider)
        if not codex and cfg.provider not in grandfathered:
            raise BadRequestError(
                f"{cfg.provider} 的个人 Key 入口已下线，请改用团队 Key"
                "（由管理员在管理端「模型」里配置）",
                "errors.llm.personal_key_retired",
            )
        # codex 与存量绑定一样要有 Key 才落库：LLM Proxy 按 key_source 分流，
        # personal 这一路查不到 UserLlmKey 会在调用时 404，比这里报错晚得多。
        pk_result = await db.execute(
            select(UserLlmKey).where(
                UserLlmKey.user_id == current_user.id,
                UserLlmKey.provider == cfg.provider,
                not_deleted(UserLlmKey),
            )
        )
        if pk_result.scalar_one_or_none() is None:
            raise NotFoundError(
                f"{cfg.provider} 的个人 Key 不存在，请先配置"
                if codex else
                f"{cfg.provider} 的个人 Key 不存在，请改用团队 Key"
            )

    from app.services.llm_config_service import write_instance_llm_configs
    applied = await write_instance_llm_configs(instance, db, body.configs, current_user.id)

    instance.llm_providers = [c.provider for c in body.configs]
    await db.commit()

    logger.info(
        "已更新实例 provider 配置: instance=%s providers=%s applied=%s",
        instance.name, [c.provider for c in body.configs], applied,
    )
    await hooks.emit("operation_audit", action="instance.llm_config_updated", target_type="instance", target_id=instance_id, actor_id=current_user.id)

    if applied:
        return ApiResponse(message="配置已写入")
    return ApiResponse(data={"pending": True}, message="配置已保存，重启后自动应用")


# backward-compat aliases for old instance llm-configs routes
@router.get("/instances/{instance_id}/llm-configs", response_model=ApiResponse[list[InstanceProviderConfigEntry]], include_in_schema=False)
async def get_instance_llm_configs(instance_id: str, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user), org_ctx=Depends(_get_current_user_dep())):
    return await get_instance_provider_configs(instance_id, db, current_user, org_ctx)


@router.put("/instances/{instance_id}/llm-configs", response_model=ApiResponse, include_in_schema=False)
async def update_instance_llm_configs(instance_id: str, body: InstanceProviderConfigUpdate, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user), org_ctx=Depends(_get_current_user_dep())):
    return await update_instance_provider_configs(instance_id, body, db, current_user, org_ctx)


@router.post("/instances/{instance_id}/restart-runtime", response_model=ApiResponse[dict])
async def restart_runtime(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    org_ctx=Depends(_get_current_user_dep()),
):
    _current_user = org_ctx
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    instance = await _get_live_instance(instance_id, db)

    from app.services.llm_config_service import restart_runtime as _restart
    result_data = await _restart(instance, db)
    await hooks.emit("operation_audit", action="instance.runtime_restarted", target_type="instance", target_id=instance_id, actor_id=current_user.id)
    return ApiResponse(data=result_data)


@router.get("/instances/{instance_id}/openclaw-providers", response_model=ApiResponse[OpenClawConfigResponse])
async def get_openclaw_providers(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    org_ctx=Depends(_get_current_user_dep()),
):
    user = org_ctx
    await instance_member_service.check_instance_access(
        instance_id, user, InstanceRole.guest, db
    )
    instance = await _get_live_instance(instance_id, db)

    if instance.runtime != "openclaw":
        return ApiResponse(data=OpenClawConfigResponse(data_source="not_applicable", providers=[]))

    from app.services.llm_config_service import read_openclaw_providers
    config = await read_openclaw_providers(instance, db)
    return ApiResponse(data=config)


@router.get("/instances/{instance_id}/llm-config", response_model=ApiResponse[list[InstanceLlmConfigInfo]])
async def get_instance_llm_config(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    org_ctx=Depends(_get_current_user_dep()),
):
    user = org_ctx
    await instance_member_service.check_instance_access(
        instance_id, user, InstanceRole.guest, db
    )
    instance = await _get_live_instance(instance_id, db)

    ipc_result = await db.execute(
        select(InstanceProviderConfig).where(
            InstanceProviderConfig.instance_id == instance.id,
            not_deleted(InstanceProviderConfig),
        )
    )
    ipc_list = ipc_result.scalars().all()

    user_keys_result = await db.execute(
        select(UserLlmKey).where(
            UserLlmKey.user_id == instance.created_by,
            not_deleted(UserLlmKey),
        )
    )
    user_keys = {k.provider: k for k in user_keys_result.scalars().all()}

    items: list[InstanceLlmConfigInfo] = []
    for c in ipc_list:
        masked = None
        if c.key_source == "personal":
            uk = user_keys.get(c.provider)
            if uk:
                masked = _mask_key(uk.api_key, uk.provider)

        items.append(InstanceLlmConfigInfo(
            provider=c.provider, key_source=c.key_source,
            api_key_masked=masked,
        ))

    return ApiResponse(data=items)


# ── EE-only Token Analytics ──────────────────────────

@router.get("/token-analytics")
async def get_org_token_analytics(
    db: AsyncSession = Depends(get_db),
    _auth: tuple = Depends(require_admin),
):
    """EE-only: 按 provider / 模型 / 实例统计全站 LLM token 用量。

    原先挂的 ``require_feature("llm_analytics") + require_org_admin`` 在 CE/EE
    拆分时被删空了（装饰器只剩一个空行），等于这条统计端点裸奔。CE 版没有
    feature gate，这里按同文件其余管理端点的口径补回管理员校验。
    """
    from app.models.llm_usage_log import LlmUsageLog

    rows = await db.execute(
        select(
            LlmUsageLog.provider,
            LlmUsageLog.model,
            LlmUsageLog.instance_id,
            func.sum(LlmUsageLog.prompt_tokens),
            func.sum(LlmUsageLog.completion_tokens),
            func.sum(LlmUsageLog.total_tokens),
            func.count(),
        ).where(
        ).group_by(
            LlmUsageLog.provider, LlmUsageLog.model, LlmUsageLog.instance_id,
        )
    )

    by_provider: list[dict] = []
    grand_prompt = 0
    grand_completion = 0
    grand_total = 0
    for row in rows.all():
        p_tok = int(row[3] or 0)
        c_tok = int(row[4] or 0)
        t_tok = int(row[5] or 0)
        grand_prompt += p_tok
        grand_completion += c_tok
        grand_total += t_tok
        by_provider.append({
            "provider": row[0],
            "model": row[1],
            "instance_id": row[2],
            "prompt_tokens": p_tok,
            "completion_tokens": c_tok,
            "total_tokens": t_tok,
            "request_count": int(row[6] or 0),
        })

    return ApiResponse(data={
        "total_prompt_tokens": grand_prompt,
        "total_completion_tokens": grand_completion,
        "total_tokens": grand_total,
        "by_provider": by_provider,
    })


@router.get(
    "/llm-usage-report",
    dependencies=[Depends(require_admin)],
)
async def get_org_llm_usage_report(
    db: AsyncSession = Depends(get_db),
    from_time: datetime | None = Query(None),
    to_time: datetime | None = Query(None),
):
    """全系统的 LLM 用量报表（汇总 / 趋势 / 模型 / AI 员工排行）。

    供门户「系统设置 - LLM 用量」页使用，限管理员，CE/EE 均可访问。
    """
    now = datetime.now(timezone.utc)
    start = from_time or (now - timedelta(days=30))
    end = to_time or now
    # to_time 仅精确到日期（前端 date 输入传 00:00:00）时扩展到当天结束，
    # 否则当天产生的用量会被 created_at <= end 过滤掉。
    if to_time is not None and to_time.time() == time(0, 0, 0):
        end = to_time + timedelta(days=1) - timedelta(microseconds=1)

    conds = [
        LlmUsageLog.created_at >= start,
        LlmUsageLog.created_at <= end,
    ]
    success = and_(
        LlmUsageLog.status_code.isnot(None),
        LlmUsageLog.status_code >= 200,
        LlmUsageLog.status_code < 300,
    )

    # 汇总
    s = (await db.execute(
        select(
            func.coalesce(func.sum(LlmUsageLog.total_tokens), 0),
            func.coalesce(func.sum(LlmUsageLog.prompt_tokens), 0),
            func.coalesce(func.sum(LlmUsageLog.completion_tokens), 0),
            func.count(LlmUsageLog.id),
            func.coalesce(func.sum(case((success, 1), else_=0)), 0),
            func.coalesce(func.avg(LlmUsageLog.latency_ms), 0),
        ).where(*conds)
    )).one()
    total_calls = int(s[3])
    success_calls = int(s[4])
    summary = {
        "total_tokens": int(s[0]),
        "prompt_tokens": int(s[1]),
        "completion_tokens": int(s[2]),
        "total_calls": total_calls,
        "success_calls": success_calls,
        "error_calls": total_calls - success_calls,
        "avg_latency_ms": int(s[5] or 0),
    }

    # 趋势（按天）
    day = func.date_trunc("day", LlmUsageLog.created_at)
    ts_rows = (await db.execute(
        select(
            day.label("day"),
            func.coalesce(func.sum(LlmUsageLog.total_tokens), 0),
            func.count(LlmUsageLog.id),
        ).where(*conds).group_by(day).order_by(day)
    )).all()
    timeseries = [
        {
            "date": d.date().isoformat() if isinstance(d, datetime) else str(d),
            "total_tokens": int(tok),
            "calls": int(calls),
        }
        for d, tok, calls in ts_rows
    ]

    # 按模型 + 凭据来源（org / personal），便于区分组织 Key 与个人 Key 用量
    model_rows = (await db.execute(
        select(
            LlmUsageLog.provider,
            LlmUsageLog.model,
            LlmUsageLog.key_source,
            func.coalesce(func.sum(LlmUsageLog.total_tokens), 0),
            func.count(LlmUsageLog.id),
            func.coalesce(func.avg(LlmUsageLog.latency_ms), 0),
        ).where(*conds)
        .group_by(LlmUsageLog.provider, LlmUsageLog.model, LlmUsageLog.key_source)
        .order_by(func.sum(LlmUsageLog.total_tokens).desc())
    )).all()
    by_model = [
        {
            "provider": provider,
            "model": model,
            "key_source": key_source,
            "total_tokens": int(tok),
            "calls": int(calls),
            "avg_latency_ms": int(lat or 0),
        }
        for provider, model, key_source, tok, calls, lat in model_rows
    ]

    # AI 员工排行（Top 10）
    inst_rows = (await db.execute(
        select(
            LlmUsageLog.instance_id,
            Instance.name,
            func.coalesce(func.sum(LlmUsageLog.total_tokens), 0),
            func.count(LlmUsageLog.id),
        ).outerjoin(Instance, Instance.id == LlmUsageLog.instance_id)
        .where(*conds)
        .group_by(LlmUsageLog.instance_id, Instance.name)
        .order_by(func.sum(LlmUsageLog.total_tokens).desc())
        .limit(10)
    )).all()
    top_instances = [
        {
            "instance_id": iid,
            "instance_name": iname,
            "total_tokens": int(tok),
            "calls": int(calls),
        }
        for iid, iname, tok, calls in inst_rows
    ]

    return ApiResponse(data={
        "summary": summary,
        "timeseries": timeseries,
        "by_model": by_model,
        "top_instances": top_instances,
    })
