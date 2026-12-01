"""外部知识库 API 连接 REST API — 系统级配置的增删改查。

挂载于 `/api/v1/external-knowledge-apis`。权限裁决在 service 层：
登录用户可创建/查看（api_key 脱敏），更新/删除限创建者 + 管理员。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import hooks
from app.core.deps import _get_current_user_or_agent_dep, get_db
from app.core.exceptions import BadRequestError
from app.schemas.knowledge import (
    DifyDatasetImportRequest,
    ExternalKnowledgeApiCreate,
    ExternalKnowledgeApiUpdate,
)
from app.services.knowledge import external_api_service

router = APIRouter()


def _ok(data=None, message: str = "success"):
    return {"code": 0, "message": message, "data": data}


@router.post("")
async def create_external_knowledge_api(
    data: ExternalKnowledgeApiCreate,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    info = await external_api_service.create_api(db, user, data)
    await hooks.emit(
        "operation_audit", action="external_knowledge_api.created",
        target_type="external_knowledge_api", target_id=info.id,
        actor_id=user.id,
    )
    return _ok(info.model_dump(mode="json"))


@router.get("")
async def list_external_knowledge_apis(
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    items = await external_api_service.list_apis(db, user)
    return _ok([i.model_dump(mode="json") for i in items])


@router.get("/{api_id}")
async def get_external_knowledge_api(
    api_id: str,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    info = await external_api_service.get_api(db, api_id, user)
    return _ok(info.model_dump(mode="json"))


@router.patch("/{api_id}")
async def update_external_knowledge_api(
    api_id: str,
    data: ExternalKnowledgeApiUpdate,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    info = await external_api_service.update_api(db, api_id, user, data)
    await hooks.emit(
        "operation_audit", action="external_knowledge_api.updated",
        target_type="external_knowledge_api", target_id=api_id,
        actor_id=user.id,
    )
    return _ok(info.model_dump(mode="json"))


@router.delete("/{api_id}")
async def delete_external_knowledge_api(
    api_id: str,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    await external_api_service.delete_api(db, api_id, user)
    await hooks.emit(
        "operation_audit", action="external_knowledge_api.deleted",
        target_type="external_knowledge_api", target_id=api_id,
        actor_id=user.id,
    )
    return _ok(None)


@router.get("/{api_id}/datasets")
async def list_dify_datasets(
    api_id: str,
    page: int = Query(1, ge=1),
    limit: int = Query(100, ge=1, le=200),
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    """获取 Dify 实例上的知识库列表，用于前端选择 external_knowledge_id。

    仅 adapter_type='dify' 的连接支持此端点。
    """
    api = await external_api_service.require_api(db, api_id)
    if api.adapter_type != "dify":
        raise BadRequestError(
            "该连接不是 Dify 类型，不支持获取知识库列表",
            "errors.knowledge.not_dify_adapter",
        )
    from app.services.knowledge import dify_adapter

    try:
        datasets = await dify_adapter.list_datasets(api, page=page, limit=limit)
    except dify_adapter.DifyAdapterError as exc:
        from app.core.exceptions import AppException

        raise AppException(
            code=50230, message=str(exc), status_code=502,
            message_key=exc.message_key,
        ) from exc
    return _ok([d.model_dump(mode="json") for d in datasets])


@router.post("/{api_id}/import")
async def import_dify_datasets(
    api_id: str,
    data: DifyDatasetImportRequest,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    """从 Dify 批量导入知识库为本地 KnowledgeBase 记录。

    仅 adapter_type='dify' 的连接支持此端点。
    每个数据集创建一条 provider='external' 的 KB，已导入的跳过。
    """
    api = await external_api_service.require_api(db, api_id)
    if api.adapter_type != "dify":
        raise BadRequestError(
            "该连接不是 Dify 类型，不支持导入知识库",
            "errors.knowledge.not_dify_adapter",
        )
    imported = await external_api_service.import_datasets(db, user, api_id, data)
    for info in imported:
        await hooks.emit(
            "operation_audit", action="knowledge_base.imported",
            target_type="knowledge_base", target_id=info.id,
            actor_id=user.id,
        )
    return _ok({
        "imported": [i.model_dump(mode="json") for i in imported],
        "skipped_count": len(data.datasets) - len(imported),
    })
