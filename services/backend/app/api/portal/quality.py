"""Quality report API — 调度任务质量评估报表。

提供 dispatch runs 的质量统计和明细，支持按组织、时间范围、状态筛选。
"""

import logging
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import _get_current_user_dep, get_db
from app.models.dispatch_run import DispatchRun
from app.schemas.common import ApiResponse, PaginatedResponse, Pagination

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/summary", response_model=ApiResponse)
async def quality_summary(
    days: int = Query(30, ge=1, le=365),
    db: AsyncSession = Depends(get_db),
    _user=Depends(_get_current_user_dep()),
):
    """获取调度任务的质量汇总。

    返回指标：
    - total_runs: 总调度次数
    - completed: 完成次数
    - failed: 失败次数
    - rated: 已评价次数
    - avg_rating: 平均评分（1-5）
    - success_rate: 成功率
    """
    since = datetime.utcnow() - timedelta(days=days)

    base = select(DispatchRun).where(
        DispatchRun.deleted_at.is_(None),
        DispatchRun.created_at >= since,
    )

    total = await db.scalar(select(func.count()).select_from(base.subquery())) or 0

    completed = await db.scalar(
        select(func.count()).select_from(
            base.where(DispatchRun.state == "done").subquery()
        )
    ) or 0

    failed = await db.scalar(
        select(func.count()).select_from(
            base.where(DispatchRun.state == "failed").subquery()
        )
    ) or 0

    # rated = outcome is not null and not empty
    rated = await db.scalar(
        select(func.count()).select_from(
            base.where(
                DispatchRun.outcome.isnot(None),
                DispatchRun.outcome != {},
            ).subquery()
        )
    ) or 0

    success_rate = (completed / total * 100) if total > 0 else 0

    return ApiResponse(data={
        "total_runs": total,
        "completed": completed,
        "failed": failed,
        "rated": rated,
        "success_rate": round(success_rate, 1),
        "days": days,
    })


@router.get("/runs", response_model=PaginatedResponse)
async def quality_runs(
    days: int = Query(30, ge=1, le=365),
    state: str | None = Query(None),
    has_outcome: bool | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    _user=Depends(_get_current_user_dep()),
):
    """获取调度任务质量明细列表。"""
    since = datetime.utcnow() - timedelta(days=days)

    query = select(DispatchRun).where(
        DispatchRun.deleted_at.is_(None),
        DispatchRun.created_at >= since,
    )
    if state:
        query = query.where(DispatchRun.state == state)
    if has_outcome is True:
        query = query.where(
            DispatchRun.outcome.isnot(None),
            DispatchRun.outcome != {},
        )
    elif has_outcome is False:
        query = query.where(
            (DispatchRun.outcome.is_(None)) |
            (DispatchRun.outcome == {}),
        )
    query = query.order_by(DispatchRun.created_at.desc())

    count_query = select(func.count()).select_from(query.subquery())
    total = await db.scalar(count_query) or 0

    items_query = query.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(items_query)
    runs = result.scalars().all()

    data = [
        {
            "id": r.id,
            "objective": r.objective,
            "state": r.state,
            "summary": r.summary[:200] if r.summary else "",
            "budget_used": r.budget_used,
            "outcome": r.outcome,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in runs
    ]
    return PaginatedResponse(
        data=data,
        pagination=Pagination(page=page, page_size=page_size, total=total),
    )


@router.post("/runs/{run_id}/outcome", response_model=ApiResponse)
async def set_run_outcome(
    run_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    _user=Depends(_get_current_user_dep()),
):
    """设置调度任务的质量评价。

    body 结构: {"status": "success|partial|failed", "rating": 1-5, "note": "..."}
    """
    result = await db.execute(
        select(DispatchRun).where(
            DispatchRun.id == run_id,
            DispatchRun.deleted_at.is_(None),
        )
    )
    run = result.scalar_one_or_none()
    if run is None:
        from app.core.exceptions import NotFoundError
        raise NotFoundError("调度任务不存在", "errors.dispatch.run_not_found")

    run.outcome = {
        "status": body.get("status", "unknown"),
        "rating": body.get("rating"),
        "note": body.get("note", ""),
        "evaluated_by": _user.id,
        "evaluated_at": datetime.utcnow().isoformat(),
    }
    await db.commit()
    return ApiResponse(data=run.outcome)
