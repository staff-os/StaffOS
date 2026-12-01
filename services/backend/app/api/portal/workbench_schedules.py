"""Workbench scheduled-task endpoints.

工作台侧的定时任务入口：组织成员可以给组织内任意可对话的 AI 员工（实例）
创建定时任务——与工作台对话的权限语义一致；但只能查看和管理自己创建的
任务。实例级（管理员视角）的管理入口在 portal instance_schedules。
"""

import asyncio
import logging

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.portal.instance_schedules import (
    _clamp_timeout,
    _validate_or_raise,
    apply_schedule_update,
)
from app.core.deps import get_db, get_project_scope
from app.core.exceptions import ConflictError, NotFoundError
from app.models.base import not_deleted
from app.models.instance import Instance
from app.models.instance_schedule import InstanceSchedule
from app.models.instance_schedule_run import InstanceScheduleRun
from app.schemas.common import ApiResponse
from app.schemas.instance_schedule import (
    InstanceScheduleRunInfo,
    InstanceScheduleUpdate,
    WorkbenchScheduleCreate,
    WorkbenchScheduleInfo,
)
from app.services import session_budget
from app.services.project_scope import ProjectScope, instance_scope_clause

logger = logging.getLogger(__name__)

router = APIRouter()


def _to_info(
    schedule: InstanceSchedule, instance: Instance, budget_used: int = 0,
) -> WorkbenchScheduleInfo:
    info = WorkbenchScheduleInfo.model_validate(schedule, from_attributes=True)
    info.instance_display_name = instance.agent_display_name or instance.name
    info.instance_theme_color = instance.agent_theme_color
    info.budget_tokens_used = budget_used
    return info


async def _load_my_schedule(
    schedule_id: str, scope: ProjectScope, db: AsyncSession,
) -> tuple[InstanceSchedule, Instance]:
    """Load a schedule created by *scope.user* on an instance visible in *scope*."""
    conditions = [
        InstanceSchedule.id == schedule_id,
        InstanceSchedule.created_by == scope.user.id,
        not_deleted(InstanceSchedule),
        not_deleted(Instance),
    ]
    if scope.project:
        conditions.append(instance_scope_clause(scope.project))
    row = (await db.execute(
        select(InstanceSchedule, Instance)
        .join(Instance, Instance.id == InstanceSchedule.instance_id)
        .where(*conditions)
    )).first()
    if not row:
        raise NotFoundError("定时任务不存在", "errors.instance_schedule.not_found")
    return row[0], row[1]


@router.get("/schedules", response_model=ApiResponse[list[WorkbenchScheduleInfo]])
async def list_my_schedules(
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    """List scheduled tasks created by the current user in the current project scope."""
    conditions = [
        InstanceSchedule.created_by == scope.user.id,
        not_deleted(InstanceSchedule),
        not_deleted(Instance),
    ]
    if scope.project:
        conditions.append(instance_scope_clause(scope.project))
    result = await db.execute(
        select(InstanceSchedule, Instance)
        .join(Instance, Instance.id == InstanceSchedule.instance_id)
        .where(*conditions)
        .order_by(InstanceSchedule.created_at.desc())
    )
    rows = result.all()
    used_map = await session_budget.schedule_tokens_used_map(
        db, [s.id for s, _ in rows if s.budget_tokens is not None],
    )
    data = [
        _to_info(schedule, instance, used_map.get(schedule.id, 0))
        for schedule, instance in rows
    ]
    return ApiResponse(data=data)


@router.post("/schedules", response_model=ApiResponse[WorkbenchScheduleInfo])
async def create_schedule(
    body: WorkbenchScheduleCreate,
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    conditions = [
        Instance.id == body.instance_id,
        not_deleted(Instance),
    ]
    if scope.project:
        conditions.append(instance_scope_clause(scope.project))
    instance = (await db.execute(
        select(Instance).where(*conditions)
    )).scalar_one_or_none()
    if not instance:
        raise NotFoundError("实例不存在", "errors.instance.not_found")
    _validate_or_raise(body.schedule_type, body.cron_expr, body.run_at)

    schedule = InstanceSchedule(
        instance_id=instance.id,
        created_by=scope.user.id,
        name=body.name,
        schedule_type=body.schedule_type,
        cron_expr=body.cron_expr if body.schedule_type == "cron" else None,
        run_at=body.run_at if body.schedule_type == "once" else None,
        message_template=body.message_template,
        is_active=body.is_active,
        timeout_minutes=_clamp_timeout(body.timeout_minutes),
        budget_tokens=body.budget_tokens,
    )
    db.add(schedule)
    await db.commit()
    await db.refresh(schedule)
    return ApiResponse(data=_to_info(schedule, instance))


@router.put("/schedules/{schedule_id}", response_model=ApiResponse[WorkbenchScheduleInfo])
async def update_schedule(
    schedule_id: str,
    body: InstanceScheduleUpdate,
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    schedule, instance = await _load_my_schedule(schedule_id, scope, db)
    apply_schedule_update(schedule, body)
    await db.commit()
    await db.refresh(schedule)
    used = (
        await session_budget.schedule_tokens_used(db, schedule.id)
        if schedule.budget_tokens is not None else 0
    )
    return ApiResponse(data=_to_info(schedule, instance, used))


@router.delete("/schedules/{schedule_id}", response_model=ApiResponse)
async def delete_schedule(
    schedule_id: str,
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    schedule, _ = await _load_my_schedule(schedule_id, scope, db)
    schedule.soft_delete()
    await db.commit()
    return ApiResponse(message="deleted")


@router.post("/schedules/{schedule_id}/run", response_model=ApiResponse)
async def run_schedule_now(
    schedule_id: str,
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    from app.services import instance_schedule_service

    schedule, _ = await _load_my_schedule(schedule_id, scope, db)
    if instance_schedule_service.is_running(schedule.id):
        raise ConflictError("该定时任务正在执行中", "errors.instance_schedule.already_running")
    asyncio.create_task(
        instance_schedule_service.execute_schedule_run(schedule.id, manual=True)
    )
    return ApiResponse(message="started")


@router.get(
    "/schedules/{schedule_id}/runs",
    response_model=ApiResponse[list[InstanceScheduleRunInfo]],
)
async def list_my_schedule_runs(
    schedule_id: str,
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    """这个定时任务的触发历史，最近的在前。

    ``last_*`` 只留得住最后一次：连着失败五次、今天成功了，界面上就只剩「成功」。
    """
    # 归属校验与其余端点同口径：只能翻自己创建的任务。
    await _load_my_schedule(schedule_id, scope, db)

    rows = (await db.execute(
        select(InstanceScheduleRun).where(
            InstanceScheduleRun.schedule_id == schedule_id,
            not_deleted(InstanceScheduleRun),
        )
        .order_by(InstanceScheduleRun.created_at.desc())
        .limit(max(1, min(200, limit)))
    )).scalars().all()

    return ApiResponse(data=[
        InstanceScheduleRunInfo.model_validate(r, from_attributes=True) for r in rows
    ])
