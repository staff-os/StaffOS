"""Memory management API — read, write, and consolidate agent memories.

Provides REST endpoints for browsing and managing the memory files of an
AI agent instance. All endpoints require instance-level access permission.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import _get_current_user_dep, get_db
from app.core.exceptions import AppException, NotFoundError
from app.models.base import not_deleted
from app.models.instance import Instance, InstanceStatus
from app.models.instance_member import InstanceMember
from app.models.memory_consolidation import MemoryConsolidation
from app.models.memory_write_record import MemoryWriteRecord
from app.schemas.common import ApiResponse
from app.schemas.memory import (
    ConsolidateRequest,
    ConsolidationAdoptResponse,
    ConsolidationInfo,
    MemoryContentResponse,
    MemoryListResponse,
    MemoryReadOnlyRequest,
    MemoryStatusResponse,
    MemoryWriteRecordInfo,
    MemoryWriteRequest,
    ProactiveToggleRequest,
    ProactiveTriggerResponse,
)
from app.services import memory_consolidation_service
from app.services.memory_service import (
    get_memory_status,
    read_memory_files,
)

logger = logging.getLogger(__name__)

router = APIRouter()


async def _get_accessible_instance(
    instance_id: str, user_id: str, db: AsyncSession,
) -> Instance:
    """Get an instance the user has access to, or raise 404/403."""
    instance = (
        await db.execute(
            select(Instance).where(
                Instance.id == instance_id,
                not_deleted(Instance),
            )
        )
    ).scalar_one_or_none()
    if instance is None:
        raise NotFoundError("实例不存在", "errors.instance.not_found")

    # Owner has full access
    if instance.created_by == user_id:
        return instance

    # Check InstanceMember
    member = (
        await db.execute(
            select(InstanceMember).where(
                InstanceMember.instance_id == instance_id,
                InstanceMember.user_id == user_id,
                InstanceMember.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if member is None:
        raise NotFoundError("实例不存在", "errors.instance.not_found")

    return instance


@router.get("/{instance_id}/memory", response_model=ApiResponse[MemoryListResponse])
async def list_memory(
    instance_id: str,
    limit: int = 20,
    db: AsyncSession = Depends(get_db),
    org_ctx=Depends(_get_current_user_dep()),
):
    """List memory files for an agent instance."""
    user = org_ctx
    instance = await _get_accessible_instance(instance_id, user.id, db)
    entries = await read_memory_files(instance, db, limit=limit)
    return ApiResponse(data=MemoryListResponse(
        instance_id=instance_id,
        entries=entries,
        total=len(entries),
    ))


@router.get("/{instance_id}/memory/status", response_model=ApiResponse[MemoryStatusResponse])
async def get_memory_status_api(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    org_ctx=Depends(_get_current_user_dep()),
):
    """Get memory system status for an agent instance."""
    user = org_ctx
    instance = await _get_accessible_instance(instance_id, user.id, db)
    status = await get_memory_status(instance, db)
    return ApiResponse(data=MemoryStatusResponse(**status))


@router.get("/{instance_id}/memory/{file_path:path}", response_model=ApiResponse[MemoryContentResponse])
async def read_memory_file(
    instance_id: str,
    file_path: str,
    db: AsyncSession = Depends(get_db),
    org_ctx=Depends(_get_current_user_dep()),
):
    """Read a specific memory file."""
    from app.services.nfs_mount import NFSMountError, remote_fs
    from app.services.runtime.registries.runtime_registry import agent_workspace_rel_for

    user = org_ctx
    instance = await _get_accessible_instance(instance_id, user.id, db)

    ws_root = agent_workspace_rel_for(instance.runtime, getattr(instance, "agent_key", None))
    full_path = f"{ws_root}/{file_path}"

    try:
        async with remote_fs(instance, db) as fs:
            content = await fs.read_text(full_path)
            if content is None:
                raise NotFoundError("记忆文件不存在", "errors.memory.file_not_found")
            return ApiResponse(data=MemoryContentResponse(
                path=file_path,
                content=content,
                size=len(content.encode("utf-8")),
            ))
    except NFSMountError:
        raise AppException(
            code=50300, message="无法连接到实例",
            message_key="errors.memory.instance_not_running", status_code=503,
        )


@router.put("/{instance_id}/memory/{file_path:path}", response_model=ApiResponse[MemoryContentResponse])
async def write_memory_file(
    instance_id: str,
    file_path: str,
    body: MemoryWriteRequest,
    db: AsyncSession = Depends(get_db),
    org_ctx=Depends(_get_current_user_dep()),
):
    """Write or update a memory file."""
    from app.services.memory_service import write_memory_path
    from app.services.nfs_mount import NFSMountError
    from app.services.runtime.registries.runtime_registry import agent_workspace_rel_for

    user = org_ctx
    instance = await _get_accessible_instance(instance_id, user.id, db)

    ws_root = agent_workspace_rel_for(instance.runtime, getattr(instance, "agent_key", None))
    full_path = f"{ws_root}/{file_path}"

    try:
        # 走 service 的统一入口而不是直接开 remote_fs：只读闸和写入审计都挂在
        # 那里，绕开就等于这条路径上的改动查不到人。
        await write_memory_path(
            instance, db, path=full_path, content=body.content,
            actor=user.id, source="api",
        )
        return ApiResponse(data=MemoryContentResponse(
            path=file_path,
            content=body.content,
            size=len(body.content.encode("utf-8")),
        ))
    except NFSMountError:
        raise AppException(
            code=50300, message="无法连接到实例",
            message_key="errors.memory.instance_not_running", status_code=503,
        )


@router.post(
    "/{instance_id}/memory/consolidate",
    response_model=ApiResponse[ConsolidationInfo],
)
async def consolidate_memory(
    instance_id: str,
    data: ConsolidateRequest | None = None,
    db: AsyncSession = Depends(get_db),
    org_ctx=Depends(_get_current_user_dep()),
):
    """排一次记忆整理，返回 ``pending`` 的作业——源记忆一个字没动。

    对位 Managed Agents 的 Dreams：输入永不被修改，整理结果是一个可以对比、
    可以不采用的新对象。要它生效得再调一次 ``/adopt``。

    整理在后台跑（输入是记忆 + 最近若干条会话，一次推理几十秒），调用方拉
    ``GET /memory/consolidations`` 看状态。
    """
    user = org_ctx
    instance = await _get_accessible_instance(instance_id, user.id, db)

    job = await memory_consolidation_service.start(
        db, instance,
        instructions=(data.instructions if data else ""), actor=user.id,
    )
    return ApiResponse(data=ConsolidationInfo.model_validate(job, from_attributes=True))


@router.get(
    "/{instance_id}/memory/consolidations",
    response_model=ApiResponse[list[ConsolidationInfo]],
)
async def list_consolidations(
    instance_id: str,
    limit: int = 20,
    db: AsyncSession = Depends(get_db),
    org_ctx=Depends(_get_current_user_dep()),
):
    """历次整理，最近的在前。没采纳的也留着——「试过、没采纳」本身要能查。"""
    user = org_ctx
    await _get_accessible_instance(instance_id, user.id, db)

    jobs = await memory_consolidation_service.list_jobs(
        db, instance_id, limit=max(1, min(100, limit)),
    )
    return ApiResponse(data=[
        ConsolidationInfo.model_validate(j, from_attributes=True) for j in jobs
    ])


@router.post(
    "/{instance_id}/memory/consolidations/{job_id}/adopt",
    response_model=ApiResponse[ConsolidationAdoptResponse],
)
async def adopt_consolidation(
    instance_id: str,
    job_id: str,
    db: AsyncSession = Depends(get_db),
    org_ctx=Depends(_get_current_user_dep()),
):
    """采纳一份整理结果：写成一个**新的**记忆文件，旧条目原样留着。

    只读实例会被 ``write_memory_path`` 的只读闸挡下（403）。
    """
    user = org_ctx
    instance = await _get_accessible_instance(instance_id, user.id, db)
    job = await _get_consolidation(instance_id, job_id, db)

    path = await memory_consolidation_service.adopt(db, instance, job, actor=user.id)
    return ApiResponse(data=ConsolidationAdoptResponse(id=job.id, adopted_path=path))


async def _get_consolidation(
    instance_id: str, job_id: str, db: AsyncSession,
) -> MemoryConsolidation:
    job = (await db.execute(
        select(MemoryConsolidation).where(
            MemoryConsolidation.id == job_id,
            MemoryConsolidation.instance_id == instance_id,
            not_deleted(MemoryConsolidation),
        ),
    )).scalar_one_or_none()
    if job is None:
        raise NotFoundError("整理作业不存在", "errors.memory.consolidation_not_found")
    return job


@router.patch(
    "/{instance_id}/memory-read-only", response_model=ApiResponse[MemoryStatusResponse],
)
async def toggle_memory_read_only(
    instance_id: str,
    body: MemoryReadOnlyRequest,
    db: AsyncSession = Depends(get_db),
    org_ctx=Depends(_get_current_user_dep()),
):
    """把记忆置为只读 / 解除只读。

    开着的时候后端所有写记忆的路径一律拒绝，自动提取那条静默跳过。给处理不可信
    输入的员工用 —— 让不可信内容写进长期记忆，等于把一次性的提示注入变成常驻的。
    """
    user = org_ctx
    instance = await _get_accessible_instance(instance_id, user.id, db)
    instance.memory_read_only = body.read_only
    await db.commit()
    await db.refresh(instance)

    status = await get_memory_status(instance, db)
    return ApiResponse(data=MemoryStatusResponse(**status))


@router.get(
    "/{instance_id}/memory-writes",
    response_model=ApiResponse[list[MemoryWriteRecordInfo]],
)
async def list_memory_writes(
    instance_id: str,
    path: str | None = None,
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    org_ctx=Depends(_get_current_user_dep()),
):
    """记忆写入审计，最近的在前。``path`` 可选，用于只看某个文件的改动史。

    记录里**没有内容本身**，只有 sha256 —— 记忆可能含敏感信息，复制进数据库等于
    又多一份要保护的副本。审计要回答的是「有没有被动过」。
    """
    user = org_ctx
    await _get_accessible_instance(instance_id, user.id, db)

    q = select(MemoryWriteRecord).where(
        MemoryWriteRecord.instance_id == instance_id,
        not_deleted(MemoryWriteRecord),
    )
    if path:
        q = q.where(MemoryWriteRecord.path.endswith(path))

    rows = (await db.execute(
        q.order_by(MemoryWriteRecord.created_at.desc()).limit(max(1, min(200, limit)))
    )).scalars().all()

    return ApiResponse(data=[
        MemoryWriteRecordInfo.model_validate(r, from_attributes=True) for r in rows
    ])


@router.post(
    "/{instance_id}/memory/{file_path:path}/redact",
    response_model=ApiResponse[MemoryContentResponse],
)
async def redact_memory_file(
    instance_id: str,
    file_path: str,
    db: AsyncSession = Depends(get_db),
    org_ctx=Depends(_get_current_user_dep()),
):
    """抹掉一个记忆文件的内容，留下审计痕。

    与删除的区别：文件还在，审计行记 ``redact``。删掉的话「这里曾经有过什么」
    这件事本身也一起没了，而那正是事后要查的。
    """
    from app.services.memory_service import REDACTED_MARKER, redact_memory
    from app.services.nfs_mount import NFSMountError
    from app.services.runtime.registries.runtime_registry import agent_workspace_rel_for

    user = org_ctx
    instance = await _get_accessible_instance(instance_id, user.id, db)

    ws_root = agent_workspace_rel_for(instance.runtime, getattr(instance, "agent_key", None))
    full_path = f"{ws_root}/{file_path}"

    try:
        await redact_memory(instance, db, path=full_path, actor=user.id)
    except NFSMountError:
        raise AppException(
            code=50300, message="无法连接到实例",
            message_key="errors.memory.instance_not_running", status_code=503,
        )

    return ApiResponse(data=MemoryContentResponse(
        path=file_path,
        content=REDACTED_MARKER,
        size=len(REDACTED_MARKER.encode("utf-8")),
    ))


@router.patch("/{instance_id}/proactive/enabled", response_model=ApiResponse[MemoryStatusResponse])
async def toggle_proactive(
    instance_id: str,
    body: ProactiveToggleRequest,
    db: AsyncSession = Depends(get_db),
    org_ctx=Depends(_get_current_user_dep()),
):
    """Toggle proactive follow-up for an agent instance.

    When enabled, ProactiveScheduler will check this instance for idle/business/memory
    triggers. When disabled, the scheduler skips it entirely.
    """
    user = org_ctx
    instance = await _get_accessible_instance(instance_id, user.id, db)
    instance.proactive_enabled = body.enabled
    await db.commit()
    await db.refresh(instance)

    status = await get_memory_status(instance, db)
    return ApiResponse(data=MemoryStatusResponse(**status))


@router.post("/{instance_id}/proactive/trigger", response_model=ApiResponse[ProactiveTriggerResponse])
async def trigger_proactive(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    org_ctx=Depends(_get_current_user_dep()),
):
    """Manually trigger a proactive conversation for an agent instance."""
    import asyncio
    from datetime import datetime, timezone

    from app.models.instance_schedule import InstanceSchedule
    from app.services import instance_schedule_service
    from app.services.memory_service import build_memory_context

    user = org_ctx
    instance = await _get_accessible_instance(instance_id, user.id, db)

    if instance.status != InstanceStatus.running:
        raise AppException(
            code=40000, message="实例未在运行中",
            message_key="errors.memory.instance_not_running", status_code=400,
        )

    memory_ctx = await build_memory_context(instance, db)
    if memory_ctx:
        message = (
            "请基于你的长期记忆，主动向用户发起一个有价值的跟进对话。"
            f"\n\n记忆内容：\n{memory_ctx}"
        )
    else:
        message = "请主动向用户发起一个有价值的跟进对话，了解近期工作进展。"

    schedule = InstanceSchedule(
        instance_id=instance_id,
        created_by=user.id,
        name="proactive-manual",
        schedule_type="once",
        run_at=datetime.now(timezone.utc),
        message_template=f"[PROACTIVE] {message}",
        is_active=True,
        timeout_minutes=15,
        is_proactive=True,
    )
    db.add(schedule)
    await db.commit()
    await db.refresh(schedule)

    asyncio.create_task(
        instance_schedule_service.execute_schedule_run(schedule.id)
    )

    return ApiResponse(data=ProactiveTriggerResponse(
        instance_id=instance_id,
        success=True,
        message="主动对话已触发",
        schedule_id=schedule.id,
    ))
