"""Portal instance endpoints — with instance-level permission checks."""

import json
import logging
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import hooks
from app.core.deps import get_db
from app.core.security import get_current_user
from app.models.base import not_deleted
from app.models.cluster import Cluster
from app.models.instance import Instance
from app.models.instance_member import InstanceMember, InstanceRole
from app.models.user import User
from app.schemas.backup import CloneRequest, RestoreRequest
from app.schemas.common import ApiResponse
from app.schemas.deploy import DeployRecordInfo
from app.schemas.instance import InstanceDetail, InstanceInfo, UpdateConfigRequest
from app.services import agent_config_version as config_version_service, instance_member_service, instance_service
from app.services.knowledge import kb_service
from app.services.runtime.registries.compute_registry import require_k8s_client

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/check-slug", response_model=ApiResponse[dict])
async def check_slug(
    slug: str = Query(..., min_length=1),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    data = await instance_service.check_slug_conflict(slug, db)
    return ApiResponse(data=data)


@router.get("", response_model=ApiResponse[list[InstanceInfo]])
async def list_instances(
    cluster_id: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    query = (
        select(Instance, InstanceMember.role)
        .outerjoin(
            InstanceMember,
            (InstanceMember.instance_id == Instance.id)
            & (InstanceMember.user_id == current_user.id)
            & (InstanceMember.deleted_at.is_(None)),
        )
        .where(not_deleted(Instance))
        .order_by(Instance.created_at.desc())
    )
    if cluster_id:
        query = query.where(Instance.cluster_id == cluster_id)

    query = instance_member_service.apply_accessible_filter(
        query, current_user.id, db
    )

    result = await db.execute(query)

    from app.services.tunnel import tunnel_adapter
    connected = tunnel_adapter.connected_instances
    health_corrected = False

    items = []
    for inst, member_role in result.all():
        if inst.status == "running" and inst.health_status != "healthy" and inst.id in connected:
            inst.health_status = "healthy"
            health_corrected = True
        info = InstanceInfo.model_validate(inst)
        info.my_role = member_role or (
            InstanceRole.admin
            if (current_user.is_super_admin or current_user.role == "admin")
            else None
        )
        items.append(info)

    if health_corrected:
        try:
            await db.commit()
        except Exception:
            logger.debug("列表 tunnel 健康修正持久化失败（非致命）")

    return ApiResponse(data=items)


@router.get("/{instance_id}", response_model=ApiResponse[InstanceDetail])
async def get_instance(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.viewer, db
    )
    data = await instance_service.get_instance_detail(instance_id, db)
    data.my_role = await instance_member_service.get_user_instance_role(
        instance_id, current_user, db
    )
    return ApiResponse(data=data)


class ScaleBody(BaseModel):
    replicas: int


@router.delete("/{instance_id}", response_model=ApiResponse)
async def delete_instance(
    instance_id: str,
    delete_k8s: bool = Query(True),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    await instance_service.delete_instance(instance_id, db, delete_k8s)
    await hooks.emit("operation_audit", action="instance.deleted", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"delete_k8s": delete_k8s, "source": "portal"})
    await _cascade_soft_delete_members(instance_id, db)
    return ApiResponse(message="实例已删除")


@router.post("/{instance_id}/scale", response_model=ApiResponse)
async def scale_instance(
    instance_id: str,
    body: ScaleBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    await instance_service.scale_instance(instance_id, body.replicas, db)
    await hooks.emit("operation_audit", action="instance.scaled", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"replicas": body.replicas, "source": "portal"})
    return ApiResponse(message=f"已扩缩容至 {body.replicas} 副本")


@router.post("/{instance_id}/restart", response_model=ApiResponse)
async def restart_instance(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    logger.info("用户 %s (%s) 请求重启实例 %s", current_user.name, current_user.id, instance_id)
    await instance_service.restart_instance(instance_id, db)
    await hooks.emit("operation_audit", action="instance.restart", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"source": "portal"})
    return ApiResponse(message="已触发重启，实例将在数秒后恢复")


class RenameInstanceRequest(BaseModel):
    name: str


@router.put("/{instance_id}/name", response_model=ApiResponse)
async def rename_instance(
    instance_id: str,
    body: RenameInstanceRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    stmt = select(Instance).where(Instance.id == instance_id, Instance.deleted_at.is_(None))
    result = await db.execute(stmt)
    inst = result.scalar_one_or_none()
    if not inst:
        from app.core.exceptions import NotFoundError
        raise NotFoundError(f"Instance {instance_id} not found")

    inst.name = body.name
    await db.commit()
    await hooks.emit("operation_audit", action="instance.renamed", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"new_name": body.name, "source": "portal"})
    return ApiResponse(data={"name": body.name})


class AgentProfileRequest(BaseModel):
    """AI 员工身份（基本设置）局部更新——仅传入字段会被写入。"""
    name: str | None = None
    description: str | None = None
    style: str | None = None
    avatar_url: str | None = None
    # 乐观锁：带上你读到的配置版本，不匹配返 409；省略则 last-write-wins。
    # 见 app/services/agent_config_version.py::ensure_version_match
    expected_config_version: int | None = None


@router.patch("/{instance_id}/agent-profile", response_model=ApiResponse)
async def update_agent_profile(
    instance_id: str,
    body: AgentProfileRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """更新 AI 员工的身份信息（名称 / 描述 / 风格 / 头像）。"""
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    stmt = select(Instance).where(Instance.id == instance_id, Instance.deleted_at.is_(None))
    result = await db.execute(stmt)
    inst = result.scalar_one_or_none()
    if not inst:
        from app.core.exceptions import NotFoundError
        raise NotFoundError(f"Instance {instance_id} not found")

    await config_version_service.ensure_version_match(
        db, inst, body.expected_config_version,
    )

    changed: dict = {}
    if body.name is not None and body.name.strip():
        inst.name = body.name.strip()
        changed["name"] = inst.name
    if body.description is not None:
        inst.agent_description = body.description
        changed["description"] = body.description
    if body.style is not None:
        inst.agent_style = body.style or None
        changed["style"] = inst.agent_style
    if body.avatar_url is not None:
        inst.agent_avatar_url = body.avatar_url or None
        changed["avatar_url"] = inst.agent_avatar_url

    if changed:
        # 人设是能力画像的输入，改了就得让分诊链路重算
        from app.services.triage import capability_profile
        await capability_profile.mark_stale(db, instance_id)
        # 顺手推进配置版本，让界面上的版本号立刻跟上。记不上不该拖垮改名本身，
        # 漏了也只是延后到下次开会话时补 —— 见 agent_config_version 的模块说明。
        await config_version_service.ensure_current_version_safe(db, inst)

    await db.commit()
    await hooks.emit(
        "operation_audit",
        action="instance.agent_profile_updated",
        target_type="instance",
        target_id=instance_id,
        actor_id=current_user.id,
        details={"changed": list(changed.keys()), "source": "portal"},
    )
    return ApiResponse(data={
        "name": inst.name,
        "description": inst.agent_description,
        "style": inst.agent_style,
        "avatar_url": inst.agent_avatar_url,
    })


class AgentVisibilityRequest(BaseModel):
    """智能体可见性：private=仅成员可见；global=全站共享（其他人只读可对话）。"""
    visibility: Literal["private", "global"]
    expected_config_version: int | None = None


@router.patch("/{instance_id}/visibility", response_model=ApiResponse)
async def update_agent_visibility(
    instance_id: str,
    body: AgentVisibilityRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """开关 AI 员工的全站共享。

    开启后所有登录用户在实例列表与工作台员工选择器里都能看到它，并可发起对话，
    但对它只有 guest 只读权限——改配置、看运维信息仍需成为成员。
    """
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    stmt = select(Instance).where(Instance.id == instance_id, Instance.deleted_at.is_(None))
    inst = (await db.execute(stmt)).scalar_one_or_none()
    if not inst:
        from app.core.exceptions import NotFoundError
        raise NotFoundError(f"Instance {instance_id} not found")

    await config_version_service.ensure_version_match(
        db, inst, body.expected_config_version,
    )
    inst.agent_visibility = body.visibility
    await config_version_service.ensure_current_version_safe(db, inst)
    await db.commit()
    await hooks.emit(
        "operation_audit",
        action="instance.visibility_updated",
        target_type="instance",
        target_id=instance_id,
        actor_id=current_user.id,
        details={"visibility": body.visibility, "source": "portal"},
    )
    return ApiResponse(data={"agent_visibility": inst.agent_visibility})


class AutoDispatchRequest(BaseModel):
    """是否参与自动路由（统一工作入口按目标自动派活）。"""
    enabled: bool
    expected_config_version: int | None = None


@router.patch("/{instance_id}/auto-dispatch", response_model=ApiResponse)
async def update_auto_dispatch(
    instance_id: str,
    body: AutoDispatchRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """开关 AI 员工的自动路由准入。

    关闭（默认）时它不进调度的候选池，用户仍可在工作台里手动选中它对话。
    """
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    stmt = select(Instance).where(Instance.id == instance_id, Instance.deleted_at.is_(None))
    inst = (await db.execute(stmt)).scalar_one_or_none()
    if not inst:
        from app.core.exceptions import NotFoundError
        raise NotFoundError(f"Instance {instance_id} not found")
    await config_version_service.ensure_version_match(
        db, inst, body.expected_config_version,
    )
    inst.auto_dispatch_enabled = body.enabled
    await config_version_service.ensure_current_version_safe(db, inst)
    await db.commit()
    await hooks.emit(
        "operation_audit",
        action="instance.auto_dispatch_updated",
        target_type="instance",
        target_id=instance_id,
        actor_id=current_user.id,
        details={"enabled": body.enabled, "source": "portal"},
    )
    return ApiResponse(data={"auto_dispatch_enabled": inst.auto_dispatch_enabled})


_AVATAR_MAX_BYTES = 4 * 1024 * 1024


@router.post("/{instance_id}/avatar", response_model=ApiResponse)
async def upload_agent_avatar(
    instance_id: str,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """上传 AI 员工头像 → 对象存储，instance.agent_avatar_url 存储 key，返回可直接展示的签名 URL。"""
    from app.core.exceptions import BadRequestError, NotFoundError
    from app.services import storage_service

    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )

    content_type = file.content_type or ""
    if not content_type.startswith("image/"):
        raise BadRequestError(message="仅支持图片文件（PNG / JPG / WebP）")
    content = await file.read()
    if not content:
        raise BadRequestError(message="文件为空")
    if len(content) > _AVATAR_MAX_BYTES:
        raise BadRequestError(message="图片不能超过 4MB")

    stmt = select(Instance).where(Instance.id == instance_id, Instance.deleted_at.is_(None))
    result = await db.execute(stmt)
    inst = result.scalar_one_or_none()
    if not inst:
        raise NotFoundError(f"Instance {instance_id} not found")

    key = await storage_service.upload_file(content, file.filename or "avatar", content_type, instance_id)
    inst.agent_avatar_url = key
    await db.commit()
    await hooks.emit(
        "operation_audit",
        action="instance.avatar_updated",
        target_type="instance",
        target_id=instance_id,
        actor_id=current_user.id,
        details={"source": "portal"},
    )

    url = await storage_service.get_presigned_url(key)
    return ApiResponse(data={"avatar_url": url, "key": key})


@router.get("/{instance_id}/history", response_model=ApiResponse[list[DeployRecordInfo]])
async def deploy_history(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.viewer, db
    )
    data = await instance_service.get_deploy_history(instance_id, db)
    return ApiResponse(data=data)


@router.put("/{instance_id}/config", response_model=ApiResponse[InstanceInfo])
async def save_config(
    instance_id: str,
    body: UpdateConfigRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    data = await instance_service.save_config(instance_id, body, db)
    await hooks.emit("operation_audit", action="instance.config_saved", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"source": "portal"})
    return ApiResponse(data=data)


@router.post("/{instance_id}/apply", response_model=ApiResponse[InstanceInfo])
async def apply_config(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    data = await instance_service.apply_config(instance_id, current_user.id, db)
    await hooks.emit("operation_audit", action="instance.config_applied", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"source": "portal"})
    return ApiResponse(data=data)


class RollbackBody(BaseModel):
    target_revision: int


@router.post("/{instance_id}/rollback", response_model=ApiResponse[InstanceInfo])
async def rollback_instance(
    instance_id: str,
    body: RollbackBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    data = await instance_service.rollback_instance(
        instance_id, body.target_revision, current_user.id, db
    )
    await hooks.emit("operation_audit", action="instance.rolled_back", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"target_revision": body.target_revision, "source": "portal"})
    return ApiResponse(data=data)


@router.post("/{instance_id}/sync-token", response_model=ApiResponse[dict])
async def sync_token(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    token = await instance_service.sync_gateway_token(instance_id, db)
    await hooks.emit("operation_audit", action="instance.token_synced", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"source": "portal"})
    return ApiResponse(data={"token": token})


@router.post("/{instance_id}/regenerate-token", response_model=ApiResponse[dict])
async def regenerate_token(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    token = await instance_service.regenerate_gateway_token(instance_id, db)
    return ApiResponse(message="已重设访问令牌，实例正在重启", data={"token": token})


@router.get("/{instance_id}/pods/{pod_name}/logs", response_model=ApiResponse[str])
async def pod_logs(
    instance_id: str,
    pod_name: str,
    container: str | None = Query(None),
    tail_lines: int = Query(200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.viewer, db
    )
    data = await instance_service.get_pod_logs(instance_id, pod_name, db, container, tail_lines)
    return ApiResponse(data=data)


@router.get("/{instance_id}/pods/{pod_name}/logs/stream")
async def pod_logs_stream(
    instance_id: str,
    pod_name: str,
    container: str | None = Query(None),
    tail_lines: int = Query(50),
    since_seconds: int | None = Query(None),
    since_time: str | None = Query(None),
    current_user: User = Depends(get_current_user),
):
    from app.core.deps import async_session_factory
    from app.core.exceptions import NotFoundError

    async with async_session_factory() as db:
        await instance_member_service.check_instance_access(
            instance_id, current_user, InstanceRole.viewer, db
        )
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


@router.post("/{instance_id}/rebuild", response_model=ApiResponse[dict])
async def rebuild_instance(
    instance_id: str,
    body: RebuildBody | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    import asyncio

    from app.services import deploy_service

    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    force_pull = (body or RebuildBody()).force_pull
    deploy_id, ctx = await deploy_service.rebuild_instance(
        instance_id, current_user.id, db, force_pull=force_pull,
    )
    task = asyncio.create_task(deploy_service.execute_rebuild_pipeline(ctx))
    deploy_service.register_deploy_task(deploy_id, task)
    await hooks.emit("operation_audit", action="instance.rebuild", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"deploy_id": deploy_id, "source": "portal", "force_pull": force_pull})
    return ApiResponse(data={"deploy_id": deploy_id})


class EngineVersionBody(BaseModel):
    image_tag: str


@router.post("/{instance_id}/engine-version", response_model=ApiResponse[dict])
async def upgrade_engine_version(
    instance_id: str,
    body: EngineVersionBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """更新 AI 员工的工作引擎版本：写入目标版本后走重建管道生效。"""
    import asyncio

    from app.core.exceptions import ConflictError
    from app.models.deploy_record import DeployAction
    from app.services import deploy_service
    from app.services.instance_carrier import is_guest

    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    # 客居实例跑的是宿主容器里的引擎，换版本得整个宿主一起换（管理端「引擎版本」）。
    # 这里必须挡在 set_engine_version 之前：它自己会 commit，等下面 rebuild_instance
    # 抛 guest_rebuild_denied 时，DB 里已经留下一个永远不会生效的 image_version。
    target = await instance_service.get_instance(instance_id, db)
    if is_guest(target):
        raise ConflictError(
            message="该智能体与其他智能体共用容器，引擎版本随宿主统一升级",
            message_key="errors.instance.guest_engine_upgrade_denied",
        )
    instance = await instance_service.set_engine_version(
        instance_id, body.image_tag, db,
    )
    deploy_id, ctx = await deploy_service.rebuild_instance(
        instance_id, current_user.id, db,
        action=DeployAction.upgrade,
    )
    task = asyncio.create_task(deploy_service.execute_rebuild_pipeline(ctx))
    deploy_service.register_deploy_task(deploy_id, task)
    await hooks.emit("operation_audit", action="instance.engine_upgraded", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"deploy_id": deploy_id, "image_version": body.image_tag, "source": "portal"})
    return ApiResponse(data={"deploy_id": deploy_id, "image_version": instance.image_version})


@router.post("/{instance_id}/backups", response_model=ApiResponse[dict])
async def create_backup(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services import backup_service

    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    backup = await backup_service.create_backup(
        instance_id, current_user.id, db,
    )
    await hooks.emit("operation_audit", action="instance.backup_created", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"backup_id": backup.id, "source": "portal"})
    return ApiResponse(data={"backup_id": backup.id})


@router.get("/{instance_id}/backups", response_model=ApiResponse[list])
async def list_backups(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.schemas.backup import BackupInfo
    from app.services import backup_service

    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.viewer, db
    )
    backups = await backup_service.list_backups(
        instance_id, db,
    )
    return ApiResponse(data=[BackupInfo.model_validate(b) for b in backups])


@router.delete("/{instance_id}/backups/{backup_id}", response_model=ApiResponse)
async def delete_backup(
    instance_id: str,
    backup_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services import backup_service

    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    await backup_service.delete_backup(backup_id, db)
    await hooks.emit("operation_audit", action="instance.backup_deleted", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"backup_id": backup_id, "source": "portal"})
    return ApiResponse(message="备份已删除")


@router.post("/{instance_id}/restore", response_model=ApiResponse[dict])
async def restore_from_backup(
    instance_id: str,
    body: RestoreRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services import backup_service

    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    deploy_id = await backup_service.restore_from_backup(
        instance_id, body.backup_id, current_user.id, db,
    )
    await hooks.emit("operation_audit", action="instance.restored", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"deploy_id": deploy_id, "source": "portal"})
    return ApiResponse(data={"deploy_id": deploy_id})


@router.post("/{instance_id}/clone", response_model=ApiResponse[dict])
async def clone_instance(
    instance_id: str,
    body: CloneRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services import backup_service

    # 可见即可克隆：口径与工作台列表一致（成员 / 组织内共享），
    # 共享实例的创建者通常不是当前用户的成员关系对象，用成员角色判定会挡住列表里看得见的智能体。
    # 副本落在克隆者名下（created_by + admin 成员），源实例本身不被改动；
    # 知识库关联按克隆者自己的读权限过滤，见 backup_service._copy_agent_settings。
    await instance_member_service.check_instance_visible(
        instance_id, current_user, db
    )
    new_id, deploy_id, skipped_kbs = await backup_service.clone_instance(
        instance_id, body.name, current_user.id, db,
        cluster_id=body.cluster_id,
    )
    await hooks.emit("operation_audit", action="instance.cloned", target_type="instance", target_id=instance_id, actor_id=current_user.id, details={"new_instance_id": new_id, "deploy_id": deploy_id, "source": "portal"})
    return ApiResponse(data={
        "instance_id": new_id,
        "deploy_id": deploy_id,
        # 因权限/可见性被跳过的知识库，交给前端提示，否则用户只能事后自己发现少了库
        "skipped_knowledge_bases": skipped_kbs,
    })


async def _cascade_soft_delete_members(instance_id: str, db: AsyncSession) -> None:
    from sqlalchemy import func, update
    await db.execute(
        update(InstanceMember)
        .where(
            InstanceMember.instance_id == instance_id,
            InstanceMember.deleted_at.is_(None),
        )
        .values(deleted_at=func.now())
    )
    await db.commit()


@router.get("/{instance_id}/knowledge-bases", response_model=ApiResponse)
async def list_instance_knowledge_bases(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """列出该 AI员工已关联的知识库。"""
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.guest, db
    )
    items = await kb_service.list_agent_kbs(db, instance_id, current_user)
    return ApiResponse(data=[i.model_dump(mode="json") for i in items])


@router.get("/{instance_id}/template-status", response_model=ApiResponse)
async def get_instance_template_status(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """该智能体来自哪个模板、模板配置落地时有哪些降级项。

    ``applied`` 为 ``apply_spec_to_instance`` 的原始明细，``degraded`` 是给用户看的
    降级说明，与创建前预检里 warning 的那几项对应。
    """
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.guest, db
    )
    inst = (
        await db.execute(
            select(Instance).where(Instance.id == instance_id, not_deleted(Instance))
        )
    ).scalar_one_or_none()
    if inst is None or not inst.template_slug:
        return ApiResponse(data=None)

    applied = inst.template_apply_result or {}
    return ApiResponse(data={
        "template_slug": inst.template_slug,
        "template_version": inst.template_version,
        "degraded": applied.get("degraded") or [],
        "applied": applied,
    })


class SetInstanceKnowledgeBasesBody(BaseModel):
    kb_ids: list[str]
    expected_config_version: int | None = None


@router.put("/{instance_id}/knowledge-bases", response_model=ApiResponse)
async def set_instance_knowledge_bases(
    instance_id: str,
    body: SetInstanceKnowledgeBasesBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """全量设置该 AI员工的知识库关联（需 editor 及以上角色）。"""
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    inst = (await db.execute(
        select(Instance).where(
            Instance.id == instance_id, not_deleted(Instance),
        )
    )).scalar_one_or_none()
    if not inst:
        from app.core.exceptions import NotFoundError
        raise NotFoundError(f"Instance {instance_id} not found")
    await config_version_service.ensure_version_match(
        db, inst, body.expected_config_version,
    )
    await kb_service.set_agent_links(db, instance_id, body.kb_ids, current_user)
    await config_version_service.ensure_current_version_safe(db, inst)
    await db.commit()
    await hooks.emit(
        "operation_audit", action="instance.knowledge_bases_updated",
        target_type="instance", target_id=instance_id,
        actor_id=current_user.id,
        details={"kb_count": len(set(body.kb_ids)), "source": "portal"},
    )
    return ApiResponse(message="知识库关联已更新")


# ── 配置版本 ─────────────────────────────────────────────


class ConfigVersionInfo(BaseModel):
    """一条配置版本。``snapshot`` 只在单条查询里返回，列表里省掉。"""

    version: int
    created_at: str
    archived: bool
    snapshot_hash: str
    snapshot: dict | None = None


class ConfigVersionListResponse(BaseModel):
    versions: list[ConfigVersionInfo]
    current_version: int | None = None
    # 快照覆盖了什么、刻意没覆盖什么。随响应返回，免得看的人当成全量配置。
    covers: dict


def _version_info(row, *, with_snapshot: bool) -> ConfigVersionInfo:
    return ConfigVersionInfo(
        version=row.version,
        created_at=row.created_at.isoformat() if row.created_at else "",
        archived=row.archived_at is not None,
        snapshot_hash=row.snapshot_hash,
        snapshot=row.snapshot if with_snapshot else None,
    )


@router.get("/{instance_id}/permissions", response_model=ApiResponse[dict])
async def get_instance_permissions(
    instance_id: str,
    workspace_id: str = Query(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """这个 AI 员工**被允许做什么**。

    与「历史上被授予过什么」（``TrustPolicy``）的区别是这个接口存在的全部理由：
    审计与合规问的是前者，而授予记录只答得出后者——一个从没被触发过的高危工具在
    授予记录里什么都不会留下。

    响应里的 ``enforced`` 会如实说明审批链当前有没有加载。策略在链未启用时是一份
    **声明**而不是门禁，把它显示成「已生效」是这个界面最容易造成的误解。

    传 ``workspace_id`` 才能带上该工作区里已有的「一直允许」授予。
    """
    from app.services import tool_permissions

    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.viewer, db
    )
    instance = (await db.execute(
        select(Instance).where(
            Instance.id == instance_id, Instance.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if not instance:
        from app.core.exceptions import NotFoundError
        raise NotFoundError(f"Instance {instance_id} not found")

    data = await tool_permissions.effective_permissions(
        db, instance, workspace_id=workspace_id,
    )
    return ApiResponse(data=data)


@router.get(
    "/{instance_id}/config-versions",
    response_model=ApiResponse[ConfigVersionListResponse],
)
async def list_config_versions(
    instance_id: str,
    include_archived: bool = Query(False),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """这个 AI 员工的配置版本历史，最新在前。

    读接口给 viewer：能对话的人就该能看到「它当时是什么配置」，那正是归因要的。
    """
    from app.models.agent_config_version import AgentConfigVersion

    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.viewer, db
    )
    q = select(AgentConfigVersion).where(
        AgentConfigVersion.instance_id == instance_id,
        not_deleted(AgentConfigVersion),
    )
    if not include_archived:
        q = q.where(AgentConfigVersion.archived_at.is_(None))
    rows = (await db.execute(
        q.order_by(AgentConfigVersion.version.desc()).limit(limit)
    )).scalars().all()

    return ApiResponse(data=ConfigVersionListResponse(
        versions=[_version_info(r, with_snapshot=False) for r in rows],
        current_version=await config_version_service.current_version_number(
            db, instance_id,
        ),
        covers=config_version_service.SNAPSHOT_COVERS,
    ))


@router.get(
    "/{instance_id}/config-versions/{version}",
    response_model=ApiResponse[ConfigVersionInfo],
)
async def get_config_version(
    instance_id: str,
    version: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """单条配置版本，含完整快照。

    归档的也查得到：会话钉住的版本不能因为有人嫌列表长就变成查无此项。
    """
    from app.models.agent_config_version import AgentConfigVersion

    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.viewer, db
    )
    row = (await db.execute(
        select(AgentConfigVersion).where(
            AgentConfigVersion.instance_id == instance_id,
            AgentConfigVersion.version == version,
            not_deleted(AgentConfigVersion),
        )
    )).scalar_one_or_none()
    if row is None:
        from app.core.exceptions import NotFoundError
        raise NotFoundError(
            f"配置版本 v{version} 不存在", "errors.instance.config_version_not_found",
        )
    return ApiResponse(data=_version_info(row, with_snapshot=True))


@router.post(
    "/{instance_id}/config-versions/{version}/archive",
    response_model=ApiResponse[ConfigVersionInfo],
)
async def archive_config_version(
    instance_id: str,
    version: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """归档一条配置版本 —— 只从默认列表里隐去，不删除。

    对位 Managed Agents 的「归档而非删除」：已经钉了这个版本的会话仍要能查到它，
    否则归因链断在这里。当前版本不能归档：它就是这个员工此刻的样子。
    """
    from app.models.agent_config_version import AgentConfigVersion

    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    row = (await db.execute(
        select(AgentConfigVersion).where(
            AgentConfigVersion.instance_id == instance_id,
            AgentConfigVersion.version == version,
            not_deleted(AgentConfigVersion),
        )
    )).scalar_one_or_none()
    if row is None:
        from app.core.exceptions import NotFoundError
        raise NotFoundError(
            f"配置版本 v{version} 不存在", "errors.instance.config_version_not_found",
        )
    current = await config_version_service.current_version_number(db, instance_id)
    if current == version:
        from app.core.exceptions import BadRequestError
        raise BadRequestError(
            "当前版本不能归档", "errors.instance.config_version_is_current",
        )
    if row.archived_at is None:
        row.archived_at = datetime.now(timezone.utc)
        await db.commit()
    return ApiResponse(data=_version_info(row, with_snapshot=False))
