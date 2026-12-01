"""EE 全局操作审计查询与导出 API（管理后台）。

挂载于 ee_admin_router，最终路径 /api/v1/admin/audit/audit-logs。
与 CE 的 app/api/audit.py（限管理员）区别：
  - 全局聚合查询，限平台超管
  - 支持 actor_type / actor_id / workspace_id 等更细维度过滤
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audit import (
    _csv_response,
    _enrich_actor_names,
    _json_response,
    _serialize,
)
from app.core.deps import get_db, require_super_admin_dep
from app.models.operation_audit_log import OperationAuditLog
from app.schemas.common import PaginatedResponse, Pagination

router = APIRouter()


def _build_query(
    *,
    workspace_id: str | None,
    action: str | None,
    target_type: str | None,
    actor_type: str | None,
    actor_id: str | None,
    from_time: datetime | None,
    to_time: datetime | None,
):
    q = select(OperationAuditLog)

    if workspace_id:
        q = q.where(OperationAuditLog.workspace_id == workspace_id)
    if action:
        q = q.where(OperationAuditLog.action.ilike(f"%{action}%"))
    if target_type:
        q = q.where(OperationAuditLog.target_type == target_type)
    if actor_type:
        q = q.where(OperationAuditLog.actor_type == actor_type)
    if actor_id:
        q = q.where(OperationAuditLog.actor_id == actor_id)
    if from_time:
        q = q.where(OperationAuditLog.created_at >= from_time)
    if to_time:
        q = q.where(OperationAuditLog.created_at <= to_time)

    return q


@router.get("/audit-logs", response_model=PaginatedResponse)
async def list_audit_logs(
    db: AsyncSession = Depends(get_db),
    _admin=Depends(require_super_admin_dep),
    workspace_id: str | None = Query(None),
    action: str | None = Query(None),
    target_type: str | None = Query(None),
    actor_type: str | None = Query(None),
    actor_id: str | None = Query(None),
    from_time: datetime | None = Query(None),
    to_time: datetime | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    base = _build_query(
        workspace_id=workspace_id, action=action,
        target_type=target_type, actor_type=actor_type, actor_id=actor_id,
        from_time=from_time, to_time=to_time,
    )

    count_q = select(func.count()).select_from(base.subquery())
    total = (await db.execute(count_q)).scalar() or 0

    rows_q = (
        base.order_by(OperationAuditLog.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = (await db.execute(rows_q)).scalars().all()

    name_map = await _enrich_actor_names(db, rows)

    return PaginatedResponse(
        data=[_serialize(r, name_map) for r in rows],
        pagination=Pagination(page=page, page_size=page_size, total=total),
    )


@router.get("/audit-logs/export")
async def export_audit_logs(
    db: AsyncSession = Depends(get_db),
    _admin=Depends(require_super_admin_dep),
    workspace_id: str | None = Query(None),
    action: str | None = Query(None),
    target_type: str | None = Query(None),
    actor_type: str | None = Query(None),
    actor_id: str | None = Query(None),
    from_time: datetime | None = Query(None),
    to_time: datetime | None = Query(None),
    format: str = Query("json", pattern="^(json|csv)$"),
    limit: int = Query(5000, ge=1, le=50000),
):
    base = _build_query(
        workspace_id=workspace_id, action=action,
        target_type=target_type, actor_type=actor_type, actor_id=actor_id,
        from_time=from_time, to_time=to_time,
    )
    rows_q = base.order_by(OperationAuditLog.created_at.desc()).limit(limit)
    rows = (await db.execute(rows_q)).scalars().all()

    name_map = await _enrich_actor_names(db, rows)
    data = [_serialize(r, name_map) for r in rows]

    if format == "csv":
        return _csv_response(data)
    return _json_response(data)
