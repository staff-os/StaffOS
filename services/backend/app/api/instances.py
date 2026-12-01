"""Instance management endpoints."""

import json
import logging

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import hooks
from app.core.deps import _get_current_user_dep, get_db
from app.core.exceptions import NotFoundError
from app.core.security import get_current_user
from app.models.cluster import Cluster
from app.models.user import User
from app.schemas.backup import CloneRequest, RestoreRequest
from app.schemas.common import ApiResponse
from app.schemas.deploy import DeployRecordInfo
from app.schemas.instance import InstanceDetail, InstanceInfo, RenameInstanceRequest, UpdateConfigRequest
from app.services import instance_service
from app.services.runtime.registries.compute_registry import require_k8s_client

logger = logging.getLogger(__name__)

instance_read_router = APIRouter()
instance_write_router = APIRouter()


@instance_read_router.get("/check-slug", response_model=ApiResponse[dict])
async def check_slug(
    slug: str = Query(..., min_length=1),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    """检查实例标识（slug）是否已被占用。"""
    data = await instance_service.check_slug_conflict(slug, db)
    return ApiResponse(data=data)


@instance_read_router.get("/check-name", response_model=ApiResponse[dict], deprecated=True)
async def check_name(
    name: str = Query(..., min_length=1),
    cluster_id: str = Query(...),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    """(已弃用) 检查实例名称冲突，保留供管理端过渡期使用。"""
    import re as _re

    from app.models.instance import Instance
    safe_name = _re.sub(r"[^a-z0-9-]", "-", name.lower()).strip("-")
    safe_name = _re.sub(r"-{2,}", "-", safe_name)
    result = await db.execute(
        select(Instance).where(
            Instance.cluster_id == cluster_id,
            Instance.deleted_at.is_(None),
        )
    )
    for inst in result.scalars().all():
        if inst.name == name:
            return ApiResponse(data={"conflict": True, "reason": f"实例名称 \"{name}\" 已存在"})
        inst_safe = _re.sub(r"[^a-z0-9-]", "-", inst.name.lower()).strip("-")
        inst_safe = _re.sub(r"-{2,}", "-", inst_safe)
        if inst_safe == safe_name:
            return ApiResponse(data={"conflict": True, "reason": "名称清洗后与已有实例冲突"})
    return ApiResponse(data={"conflict": False, "reason": ""})


@instance_read_router.get("", response_model=ApiResponse[list[InstanceInfo]])
async def list_instances(
    cluster_id: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    """实例列表。"""
    data = await instance_service.list_instances(db, cluster_id)
    return ApiResponse(data=data)


@instance_read_router.get("/{instance_id}", response_model=ApiResponse[InstanceDetail])
async def get_instance(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """实例详情（含 Pod 实时信息）。"""
    data = await instance_service.get_instance_detail(instance_id, db)
    return ApiResponse(data=data)


@instance_write_router.delete("/{instance_id}", response_model=ApiResponse)
async def delete_instance(
    instance_id: str,
    delete_k8s: bool = Query(True),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """删除实例。"""
    await instance_service.delete_instance(instance_id, db, delete_k8s)
    await hooks.emit("operation_audit", action="instance.deleted", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"delete_k8s": delete_k8s, "source": "admin"})
    return ApiResponse(message="实例已删除")


class ScaleBody(BaseModel):
    replicas: int


@instance_write_router.post("/{instance_id}/scale", response_model=ApiResponse)
async def scale_instance(
    instance_id: str,
    body: ScaleBody,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """扩缩容。"""
    await instance_service.scale_instance(instance_id, body.replicas, db)
    await hooks.emit("operation_audit", action="instance.scaled", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"replicas": body.replicas, "source": "admin"})
    return ApiResponse(message=f"已扩缩容至 {body.replicas} 副本")


@instance_write_router.post("/{instance_id}/restart", response_model=ApiResponse)
async def restart_instance(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """重启实例（scale 0 -> scale N）。"""
    logger.info("用户 %s (%s) 请求重启实例 %s", current_user.name, current_user.id, instance_id)
    await instance_service.restart_instance(instance_id, db)
    await hooks.emit("operation_audit", action="instance.restart", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"source": "admin"})
    return ApiResponse(message="已触发重启，实例将在数秒后恢复")


@instance_read_router.get("/{instance_id}/history", response_model=ApiResponse[list[DeployRecordInfo]])
async def deploy_history(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """部署历史。"""
    data = await instance_service.get_deploy_history(instance_id, db)
    return ApiResponse(data=data)


@instance_write_router.put("/{instance_id}/name", response_model=ApiResponse)
async def rename_instance(
    instance_id: str,
    body: RenameInstanceRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """重命名实例。"""
    from app.core.exceptions import NotFoundError
    from app.models.instance import Instance

    stmt = select(Instance).where(Instance.id == instance_id, Instance.deleted_at.is_(None))
    result = await db.execute(stmt)
    inst = result.scalar_one_or_none()
    if not inst:
        raise NotFoundError(f"Instance {instance_id} not found")

    inst.name = body.name
    await db.commit()
    await hooks.emit("operation_audit", action="instance.renamed", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"new_name": body.name})
    return ApiResponse(data={"name": body.name})


@instance_write_router.put("/{instance_id}/config", response_model=ApiResponse[InstanceInfo])
async def save_config(
    instance_id: str,
    body: UpdateConfigRequest,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """保存实例配置变更到 pending_config（不立即生效）。"""
    data = await instance_service.save_config(instance_id, body, db)
    await hooks.emit("operation_audit", action="instance.config_saved", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"source": "admin"})
    return ApiResponse(data=data)


@instance_write_router.post("/{instance_id}/apply", response_model=ApiResponse[InstanceInfo])
async def apply_config(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """将 pending_config 应用到 K8s，触发滚动更新。"""
    data = await instance_service.apply_config(instance_id, current_user.id, db)
    await hooks.emit("operation_audit", action="instance.config_applied", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"source": "admin"})
    return ApiResponse(data=data)


class RollbackBody(BaseModel):
    target_revision: int


@instance_write_router.post("/{instance_id}/rollback", response_model=ApiResponse[InstanceInfo])
async def rollback_instance(
    instance_id: str,
    body: RollbackBody,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """回滚到指定版本。"""
    data = await instance_service.rollback_instance(
        instance_id, body.target_revision, current_user.id, db,
    )
    await hooks.emit("operation_audit", action="instance.rolled_back", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"target_revision": body.target_revision, "source": "admin"})
    return ApiResponse(data=data)


@instance_write_router.post("/{instance_id}/sync-token", response_model=ApiResponse[dict])
async def sync_token(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """从运行中的 Pod 获取 Gateway Token 并回填到 DB。"""
    token = await instance_service.sync_gateway_token(instance_id, db)
    await hooks.emit("operation_audit", action="instance.token_synced", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"source": "admin"})
    return ApiResponse(data={"token": token})


@instance_write_router.post(
    "/{instance_id}/gateway-token/rotate", response_model=ApiResponse[dict],
)
async def rotate_gateway_token(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """给实例换一把 LLM 网关 token，并把它下发到运行时。

    用途是**撤销**：这把 token 一旦泄漏（旧备份、日志、容器里的一次 cat），
    在能轮换之前只能重建实例。

    改的是数据目录里的 provider 配置 + 重启引擎进程，**不重建 Pod**。旧 token 在
    宽限期内仍被网关接受，覆盖「写配置 → 重启 → 新进程发第一个请求」这一段，
    见 ``services/instance_gateway_token``。

    不回显新 token：它的唯一用途是被写进实例配置，接口回显只是多一处它出现的地方。
    """
    from app.services import instance_gateway_token

    instance = await instance_service.get_instance(instance_id, db)
    await instance_gateway_token.rotate(instance, db)
    await db.commit()
    await hooks.emit(
        "operation_audit", action="instance.gateway_token_rotated",
        target_type="instance", target_id=instance_id, actor_id=current_user.id,
        details={"source": "admin"},
    )
    return ApiResponse(data={"rotated": True})


@instance_read_router.get("/{instance_id}/pods/{pod_name}/logs", response_model=ApiResponse[str])
async def pod_logs(
    instance_id: str,
    pod_name: str,
    container: str | None = Query(None),
    tail_lines: int = Query(200),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """获取 Pod 日志。"""
    data = await instance_service.get_pod_logs(instance_id, pod_name, db, container, tail_lines)
    return ApiResponse(data=data)


@instance_read_router.get("/{instance_id}/pods/{pod_name}/logs/stream")
async def pod_logs_stream(
    instance_id: str,
    pod_name: str,
    container: str | None = Query(None),
    tail_lines: int = Query(50),
    since_seconds: int | None = Query(None, description="最近 N 秒的日志"),
    since_time: str | None = Query(None, description="ISO 8601 起始时间"),
    current_user=Depends(_get_current_user_dep()),
):
    """SSE 流: 实时 Pod 日志，支持时间范围筛选。"""
    from app.core.deps import async_session_factory

    async with async_session_factory() as db:
        instance = await instance_service.get_instance(instance_id, db)
        result = await db.execute(
            select(Cluster).where(Cluster.id == instance.cluster_id, Cluster.deleted_at.is_(None))
        )
        cluster = result.scalar_one_or_none()
        if not cluster:
            raise NotFoundError("集群不存在")
        k8s = await require_k8s_client(cluster)

    async def generate():
        try:
            async for line in k8s.stream_pod_logs(
                instance.namespace, pod_name, container, tail_lines,
                since_seconds=since_seconds,
                since_time=since_time,
            ):
                data = json.dumps({"line": line})
                yield f"event: log\ndata: {data}\n\n"
        except Exception as e:
            logger.warning("日志流中断: %s", e)
            yield f"event: error\ndata: {json.dumps({'message': str(e)})}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")


# ── Disaster recovery: rebuild / backup / restore / clone ──


class RebuildBody(BaseModel):
    """重建请求体。

    ``force_pull`` 默认 True：用户点「重新部署」的意图就是拿最新镜像。引擎镜像的
    tag 跟的是上游版本，平台侧的 bridge 改了 tag 照旧，不强制拉就会一直跑旧镜像。
    留出 False 是给「只想重建资源、不想动镜像」的排障场景。
    """

    force_pull: bool = True


@instance_write_router.post("/{instance_id}/rebuild", response_model=ApiResponse[dict])
async def rebuild_instance(
    instance_id: str,
    body: RebuildBody | None = None,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    import asyncio

    from app.services import deploy_service

    force_pull = (body or RebuildBody()).force_pull
    deploy_id, ctx = await deploy_service.rebuild_instance(
        instance_id, current_user.id, db, force_pull=force_pull,
    )
    task = asyncio.create_task(deploy_service.execute_rebuild_pipeline(ctx))
    deploy_service.register_deploy_task(deploy_id, task)
    await hooks.emit("operation_audit", action="instance.rebuild", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"deploy_id": deploy_id, "source": "admin", "force_pull": force_pull})
    return ApiResponse(data={"deploy_id": deploy_id})


@instance_write_router.post("/{instance_id}/backups", response_model=ApiResponse[dict])
async def create_backup(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    from app.services import backup_service

    backup = await backup_service.create_backup(
        instance_id, current_user.id, db
    )
    await hooks.emit("operation_audit", action="instance.backup_created", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"backup_id": backup.id, "source": "admin"})
    return ApiResponse(data={"backup_id": backup.id})


@instance_read_router.get("/{instance_id}/backups", response_model=ApiResponse[list])
async def list_backups(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    from app.schemas.backup import BackupInfo
    from app.services import backup_service

    backups = await backup_service.list_backups(instance_id, db)
    return ApiResponse(data=[BackupInfo.model_validate(b) for b in backups])


@instance_write_router.delete("/{instance_id}/backups/{backup_id}", response_model=ApiResponse)
async def delete_backup(
    instance_id: str,
    backup_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    from app.services import backup_service

    await backup_service.delete_backup(backup_id, db)
    await hooks.emit("operation_audit", action="instance.backup_deleted", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"backup_id": backup_id, "source": "admin"})
    return ApiResponse(message="备份已删除")


@instance_write_router.post("/{instance_id}/restore", response_model=ApiResponse[dict])
async def restore_from_backup(
    instance_id: str,
    body: RestoreRequest,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    from app.services import backup_service

    deploy_id = await backup_service.restore_from_backup(
        instance_id, body.backup_id, current_user.id, db
    )
    await hooks.emit("operation_audit", action="instance.restored", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"deploy_id": deploy_id, "source": "admin"})
    return ApiResponse(data={"deploy_id": deploy_id})


@instance_write_router.post("/{instance_id}/clone", response_model=ApiResponse[dict])
async def clone_instance(
    instance_id: str,
    body: CloneRequest,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    from app.services import backup_service

    new_id, deploy_id, skipped_kbs = await backup_service.clone_instance(
        instance_id, body.name, current_user.id, db,
        cluster_id=body.cluster_id,
    )
    await hooks.emit("operation_audit", action="instance.cloned", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"new_instance_id": new_id, "deploy_id": deploy_id, "source": "admin"})
    return ApiResponse(data={
        "instance_id": new_id,
        "deploy_id": deploy_id,
        # 因权限/可见性被跳过的知识库，交给前端提示，否则用户只能事后自己发现少了库
        "skipped_knowledge_bases": skipped_kbs,
    })
