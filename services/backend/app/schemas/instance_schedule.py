"""Pydantic schemas for instance scheduled tasks (cron / once triggers)."""

from __future__ import annotations

from datetime import datetime

from croniter import croniter
from pydantic import BaseModel, Field


def _validate_schedule_fields(
    schedule_type: str,
    cron_expr: str | None,
    run_at: datetime | None,
) -> None:
    """Shared validation for cron/once schedules. Raises ValueError with a
    stable message_key suffix so the API layer can map it to errors.instance_schedule.*.
    """
    if schedule_type == "cron":
        if not cron_expr:
            raise ValueError("missing_cron")
        if not croniter.is_valid(cron_expr):
            raise ValueError("invalid_cron")
    elif schedule_type == "once":
        if run_at is None:
            raise ValueError("missing_run_at")
        # naive datetime → 视为平台服务器本地时区（与 runner 的 datetime.now() 一致）
        now = datetime.now(run_at.tzinfo) if run_at.tzinfo else datetime.now()
        if run_at <= now:
            raise ValueError("run_at_in_past")
    else:
        raise ValueError("invalid_type")


class InstanceScheduleCreate(BaseModel):
    # 字段级校验（cron/run_at 组合）由端点调用 _validate_schedule_fields 完成，
    # 以便把错误映射成 errors.instance_schedule.* 的 message_key，而非 FastAPI 原生 422。
    name: str
    schedule_type: str = "cron"
    cron_expr: str | None = None
    run_at: datetime | None = None
    message_template: str
    is_active: bool = True
    timeout_minutes: int = 30
    # 该定时任务的 token 上限，按**历次触发累计**判定（不是单次运行）。
    # None = 无预算。见 app.services.session_budget。
    budget_tokens: int | None = Field(default=None, gt=0)


class InstanceScheduleUpdate(BaseModel):
    name: str | None = None
    schedule_type: str | None = None
    cron_expr: str | None = None
    run_at: datetime | None = None
    message_template: str | None = None
    is_active: bool | None = None
    timeout_minutes: int | None = None
    budget_tokens: int | None = Field(default=None, gt=0)


class InstanceScheduleInfo(BaseModel):
    id: str
    instance_id: str
    created_by: str
    name: str
    schedule_type: str
    cron_expr: str | None = None
    run_at: datetime | None = None
    message_template: str
    is_active: bool
    timeout_minutes: int = 30
    budget_tokens: int | None = None
    # 累计已消耗 token（挂了预算才算，否则恒为 0）
    budget_tokens_used: int = 0
    consecutive_failures: int = 0
    # 被系统自动暂停时的原因；用户自己停用的任务这里是空。
    paused_reason: str | None = None
    last_run_at: datetime | None = None
    last_succeeded_at: datetime | None = None
    last_status: str | None = None
    last_error: str | None = None
    last_session_id: str | None = None
    created_at: datetime | None = None


class InstanceScheduleRunInfo(BaseModel):
    """一次触发的历史记录。``last_*`` 只留得住最后一次，这里是全部。"""

    id: str
    trigger: str
    status: str
    error_type: str | None = None
    error: str | None = None
    session_id: str | None = None
    created_at: datetime | None = None
    finished_at: datetime | None = None


class WorkbenchScheduleCreate(InstanceScheduleCreate):
    """工作台创建定时任务：比实例级多一个目标智能体（实例）字段。"""

    instance_id: str


class WorkbenchScheduleInfo(InstanceScheduleInfo):
    """工作台定时任务视图：附带目标智能体的展示信息。"""

    instance_display_name: str | None = None
    instance_theme_color: str | None = None
