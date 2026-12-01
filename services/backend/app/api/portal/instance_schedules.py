"""Portal instance scheduled-task endpoints (cron / once triggers)."""

import asyncio
import logging

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db
from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.core.security import get_current_user
from app.models.base import not_deleted
from app.models.instance_member import InstanceRole
from app.models.instance_schedule import InstanceSchedule
from app.models.instance_schedule_run import InstanceScheduleRun
from app.models.user import User
from app.schemas.common import ApiResponse
from app.schemas.instance_schedule import (
    InstanceScheduleCreate,
    InstanceScheduleInfo,
    InstanceScheduleRunInfo,
    InstanceScheduleUpdate,
    _validate_schedule_fields,
)
from app.services import instance_member_service, session_budget

logger = logging.getLogger(__name__)

router = APIRouter()

_TIMEOUT_MIN = 5
_TIMEOUT_MAX = 720


def _clamp_timeout(value: int) -> int:
    return max(_TIMEOUT_MIN, min(_TIMEOUT_MAX, int(value)))


def _validate_or_raise(schedule_type: str, cron_expr: str | None, run_at) -> None:
    """Run field validation, mapping ValueError suffix to a stable message_key."""
    try:
        _validate_schedule_fields(schedule_type, cron_expr, run_at)
    except ValueError as e:
        suffix = str(e)
        messages = {
            "missing_cron": "周期任务必须提供 cron 表达式",
            "invalid_cron": "cron 表达式不合法",
            "missing_run_at": "一次性任务必须提供运行时间",
            "run_at_in_past": "运行时间必须晚于当前时间",
            "invalid_type": "调度类型不合法",
        }
        raise BadRequestError(
            messages.get(suffix, "定时任务参数错误"),
            f"errors.instance_schedule.{suffix}",
        ) from e


def apply_schedule_update(schedule: InstanceSchedule, body: InstanceScheduleUpdate) -> None:
    """Merge an update payload into *schedule* after validating the effective
    definition. Shared by the portal (instance-level) and workbench endpoints.
    """
    was_active = schedule.is_active

    # 合并后再校验：以本次请求提供的字段覆盖当前值，得到生效后的调度定义。
    eff_type = body.schedule_type if body.schedule_type is not None else schedule.schedule_type
    eff_cron = body.cron_expr if body.cron_expr is not None else schedule.cron_expr
    eff_run_at = body.run_at if body.run_at is not None else schedule.run_at
    _validate_or_raise(eff_type, eff_cron, eff_run_at)

    schedule.schedule_type = eff_type
    schedule.cron_expr = eff_cron if eff_type == "cron" else None
    schedule.run_at = eff_run_at if eff_type == "once" else None
    if body.name is not None:
        schedule.name = body.name
    if body.message_template is not None:
        schedule.message_template = body.message_template
    if body.timeout_minutes is not None:
        schedule.timeout_minutes = _clamp_timeout(body.timeout_minutes)
    if body.is_active is not None:
        schedule.is_active = body.is_active
    # 用 model_fields_set 而不是 is not None：预算要能被显式清成 None（取消上限），
    # 而其余字段的 None 一律是「本次没传」。
    #
    # 这里不套会话那条「移除单向」的规则：会话的单向性防的是跑到一半摘掉预算，
    # 定时任务的预算是一项常设配置，能改它的人本来就能删了重建，单向买不到什么。
    if "budget_tokens" in body.model_fields_set:
        schedule.budget_tokens = body.budget_tokens

    # 从停用切到启用时重置连续失败计数（对齐 workspace schedule 语义）。
    if not was_active and schedule.is_active:
        schedule.consecutive_failures = 0
        # 用户重新启用，等于认下了「我知道之前为什么被暂停」。留着那条说明会让
        # 界面在一个正在运行的任务旁边挂着「已自动暂停：…」，自相矛盾。
        schedule.paused_reason = None


async def _schedule_info(
    schedule: InstanceSchedule, db: AsyncSession,
) -> InstanceScheduleInfo:
    """单条序列化，顺带算上累计已用 token（没挂预算就不查）。"""
    info = InstanceScheduleInfo.model_validate(schedule, from_attributes=True)
    if schedule.budget_tokens is not None:
        info.budget_tokens_used = await session_budget.schedule_tokens_used(
            db, schedule.id,
        )
    return info


async def _load_schedule(
    instance_id: str, schedule_id: str, db: AsyncSession
) -> InstanceSchedule:
    schedule = (await db.execute(
        select(InstanceSchedule).where(
            InstanceSchedule.id == schedule_id,
            InstanceSchedule.instance_id == instance_id,
            not_deleted(InstanceSchedule),
        )
    )).scalar_one_or_none()
    if not schedule:
        raise NotFoundError("定时任务不存在", "errors.instance_schedule.not_found")
    return schedule


@router.get("/{instance_id}/schedules", response_model=ApiResponse[list[InstanceScheduleInfo]])
async def list_schedules(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.viewer, db
    )
    result = await db.execute(
        select(InstanceSchedule).where(
            InstanceSchedule.instance_id == instance_id,
            not_deleted(InstanceSchedule),
        ).order_by(InstanceSchedule.created_at.asc())
    )
    schedules = list(result.scalars().all())
    used_map = await session_budget.schedule_tokens_used_map(
        db, [s.id for s in schedules if s.budget_tokens is not None],
    )
    data = []
    for s in schedules:
        info = InstanceScheduleInfo.model_validate(s, from_attributes=True)
        if s.budget_tokens is not None:
            info.budget_tokens_used = used_map.get(s.id, 0)
        data.append(info)
    return ApiResponse(data=data)


@router.post("/{instance_id}/schedules", response_model=ApiResponse[InstanceScheduleInfo])
async def create_schedule(
    instance_id: str,
    body: InstanceScheduleCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    _validate_or_raise(body.schedule_type, body.cron_expr, body.run_at)

    schedule = InstanceSchedule(
        instance_id=instance_id,
        created_by=current_user.id,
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
    return ApiResponse(data=await _schedule_info(schedule, db))


@router.put("/{instance_id}/schedules/{schedule_id}", response_model=ApiResponse[InstanceScheduleInfo])
async def update_schedule(
    instance_id: str,
    schedule_id: str,
    body: InstanceScheduleUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    schedule = await _load_schedule(instance_id, schedule_id, db)
    apply_schedule_update(schedule, body)
    await db.commit()
    await db.refresh(schedule)
    return ApiResponse(data=await _schedule_info(schedule, db))


@router.delete("/{instance_id}/schedules/{schedule_id}", response_model=ApiResponse)
async def delete_schedule(
    instance_id: str,
    schedule_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    schedule = await _load_schedule(instance_id, schedule_id, db)
    schedule.soft_delete()
    await db.commit()
    return ApiResponse(message="deleted")


@router.post("/{instance_id}/schedules/{schedule_id}/run", response_model=ApiResponse)
async def run_schedule_now(
    instance_id: str,
    schedule_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    from app.services import instance_schedule_service

    schedule = await _load_schedule(instance_id, schedule_id, db)
    if instance_schedule_service.is_running(schedule.id):
        raise ConflictError("该定时任务正在执行中", "errors.instance_schedule.already_running")
    asyncio.create_task(
        instance_schedule_service.execute_schedule_run(schedule.id, manual=True)
    )
    return ApiResponse(message="started")


@router.get(
    "/{instance_id}/schedules/{schedule_id}/runs",
    response_model=ApiResponse[list[InstanceScheduleRunInfo]],
)
async def list_schedule_runs(
    instance_id: str,
    schedule_id: str,
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """这个定时任务的触发历史，最近的在前。

    ``last_*`` 只留得住最后一次，回答不了「它是从什么时候开始不对的」。
    """
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.viewer, db
    )
    # 先确认任务归属这个实例，避免拿别人的 schedule_id 越权翻历史。
    await _load_schedule(instance_id, schedule_id, db)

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
