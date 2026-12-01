"""EE LLM 用量统计报表 API（llm_analytics）。

挂载于 ee_admin_router，最终路径 /api/v1/admin/llm-analytics。
鉴权：平台超管 + feature gate llm_analytics。
基于 app.models.llm_usage_log.LlmUsageLog 做多维聚合。
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db, require_super_admin_dep
from app.models.instance import Instance
from app.models.llm_usage_log import LlmUsageLog
from app.models.user import User
from app.schemas.common import ApiResponse

router = APIRouter()


class UsageSummary(BaseModel):
    total_tokens: int
    prompt_tokens: int
    completion_tokens: int
    total_calls: int
    success_calls: int
    error_calls: int
    avg_latency_ms: int


class TimeseriesPoint(BaseModel):
    date: str
    total_tokens: int
    calls: int


class ModelUsage(BaseModel):
    provider: str
    model: str | None = None
    total_tokens: int
    calls: int
    avg_latency_ms: int


class InstanceUsage(BaseModel):
    # 平台主体的调用没有实例可归属（会话标题、智能分派、全局调度），此时为 None
    instance_id: str | None = None
    instance_name: str | None = None
    total_tokens: int
    calls: int


class LlmReport(BaseModel):
    summary: UsageSummary
    timeseries: list[TimeseriesPoint]
    by_model: list[ModelUsage]
    top_instances: list[InstanceUsage]


_SUCCESS = and_(
    LlmUsageLog.status_code.isnot(None),
    LlmUsageLog.status_code >= 200,
    LlmUsageLog.status_code < 300,
)


@router.get("/report", response_model=ApiResponse[LlmReport])
async def llm_report(
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_super_admin_dep),
    from_time: datetime | None = Query(None),
    to_time: datetime | None = Query(None),
):
    now = datetime.now(timezone.utc)
    start = from_time or (now - timedelta(days=30))
    end = to_time or now

    # to_time 仅精确到日期（前端 date 输入传 00:00:00）时，需扩展到当天结束，
    # 否则当天产生的用量会被 created_at <= end 过滤掉（"对话后查不到用量"）。
    if to_time is not None and to_time.time() == time(0, 0, 0):
        end = to_time + timedelta(days=1) - timedelta(microseconds=1)

    conds = [LlmUsageLog.created_at >= start, LlmUsageLog.created_at <= end]

    # ── summary ──
    summary_row = (
        await db.execute(
            select(
                func.coalesce(func.sum(LlmUsageLog.total_tokens), 0),
                func.coalesce(func.sum(LlmUsageLog.prompt_tokens), 0),
                func.coalesce(func.sum(LlmUsageLog.completion_tokens), 0),
                func.count(LlmUsageLog.id),
                func.coalesce(func.sum(case((_SUCCESS, 1), else_=0)), 0),
                func.coalesce(func.avg(LlmUsageLog.latency_ms), 0),
            ).where(*conds)
        )
    ).one()
    total_calls = int(summary_row[3])
    success_calls = int(summary_row[4])
    summary = UsageSummary(
        total_tokens=int(summary_row[0]),
        prompt_tokens=int(summary_row[1]),
        completion_tokens=int(summary_row[2]),
        total_calls=total_calls,
        success_calls=success_calls,
        error_calls=total_calls - success_calls,
        avg_latency_ms=int(summary_row[5] or 0),
    )

    # ── timeseries（按天）──
    day = func.date_trunc("day", LlmUsageLog.created_at)
    ts_rows = (
        await db.execute(
            select(
                day.label("day"),
                func.coalesce(func.sum(LlmUsageLog.total_tokens), 0),
                func.count(LlmUsageLog.id),
            )
            .where(*conds)
            .group_by(day)
            .order_by(day)
        )
    ).all()
    timeseries = [
        TimeseriesPoint(
            date=d.date().isoformat() if isinstance(d, datetime) else str(d),
            total_tokens=int(tok),
            calls=int(calls),
        )
        for d, tok, calls in ts_rows
    ]

    # ── by_model ──
    model_rows = (
        await db.execute(
            select(
                LlmUsageLog.provider,
                LlmUsageLog.model,
                func.coalesce(func.sum(LlmUsageLog.total_tokens), 0),
                func.count(LlmUsageLog.id),
                func.coalesce(func.avg(LlmUsageLog.latency_ms), 0),
            )
            .where(*conds)
            .group_by(LlmUsageLog.provider, LlmUsageLog.model)
            .order_by(func.sum(LlmUsageLog.total_tokens).desc())
        )
    ).all()
    by_model = [
        ModelUsage(
            provider=provider, model=model,
            total_tokens=int(tok), calls=int(calls),
            avg_latency_ms=int(lat or 0),
        )
        for provider, model, tok, calls, lat in model_rows
    ]

    # ── top_instances ──
    inst_rows = (
        await db.execute(
            select(
                LlmUsageLog.instance_id,
                Instance.name,
                func.coalesce(func.sum(LlmUsageLog.total_tokens), 0),
                func.count(LlmUsageLog.id),
            )
            .outerjoin(Instance, Instance.id == LlmUsageLog.instance_id)
            .where(*conds)
            .group_by(LlmUsageLog.instance_id, Instance.name)
            .order_by(func.sum(LlmUsageLog.total_tokens).desc())
            .limit(10)
        )
    ).all()
    top_instances = [
        InstanceUsage(
            instance_id=iid,
            # instance_id 为空的那一组是平台自己发起的推理。给它一个名字而不是
            # 过滤掉：它是唯一一块不挂在任何 AI 员工名下、用户在别处看不到的开销。
            instance_name=iname if iid else "平台内部推理",
            total_tokens=int(tok), calls=int(calls),
        )
        for iid, iname, tok, calls in inst_rows
    ]

    return ApiResponse(data=LlmReport(
        summary=summary,
        timeseries=timeseries,
        by_model=by_model,
        top_instances=top_instances,
    ))
