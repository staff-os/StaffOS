"""Admin-level workbench session management — global view across all users."""

import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db, require_admin
from app.core.exceptions import NotFoundError
from app.models.agent_run_event import AgentRunEvent
from app.models.instance import Instance
from app.models.user import User
from app.models.workbench_session import WorkbenchSession
from app.models.workspace_message import WorkspaceMessage
from app.schemas.common import ApiResponse
from app.services import workbench_service

logger = logging.getLogger(__name__)
router = APIRouter()


async def _admin_session_to_dict(
    s: WorkbenchSession,
    user_map: dict[str, User],
    instance_map: dict[str, Instance],
) -> dict[str, Any]:
    """Serialize a session for the admin view, enriching with user and instance names."""
    user = user_map.get(s.user_id)
    inst = instance_map.get(s.instance_id) if s.instance_id else None
    return {
        "id": s.id,
        "title": s.title,
        "status": s.status,
        "kind": s.kind,
        "user_id": s.user_id,
        "user_name": user.name if user else None,
        "workspace_id": s.workspace_id,
        "project_id": s.project_id,
        "instance_id": s.instance_id,
        "instance_display_name": (
            (inst.agent_display_name or inst.name) if inst is not None else None
        ),
        "message_count": s.message_count,
        "last_message_at": s.last_message_at.isoformat() if s.last_message_at else None,
        "last_message_preview": s.last_message_preview,
        "created_at": s.created_at.isoformat() if s.created_at else "",
    }


@router.get("/admin/sessions", response_model=ApiResponse[dict])
async def list_all_sessions(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    kind: str | None = Query(None, description="Filter by session kind (agent/dispatch/external)"),
    status: str | None = Query(None, description="Filter by status (active/archived)"),
    user_id: str | None = Query(None, description="Filter by user ID"),
    from_time: datetime | None = Query(None, description="ISO datetime — sessions created after this"),
    to_time: datetime | None = Query(None, description="ISO datetime — sessions created before this"),
    q: str | None = Query(None, min_length=1, description="Title search keyword"),
    db: AsyncSession = Depends(get_db),
    _admin=Depends(require_admin),
):
    """List all workbench sessions globally (admin view, no user scoping)."""
    sessions, total = await workbench_service.list_all_workbench_sessions(
        db,
        page=page,
        page_size=page_size,
        kind=kind,
        status=status,
        user_id=user_id,
        from_time=from_time,
        to_time=to_time,
        q=q,
    )

    # Batch-load users and instances to avoid N+1
    user_ids = {s.user_id for s in sessions}
    user_map: dict[str, User] = {}
    if user_ids:
        rows = await db.execute(
            select(User).where(User.id.in_(user_ids))
        )
        for u in rows.scalars().all():
            user_map[u.id] = u

    inst_ids = {s.instance_id for s in sessions if s.instance_id}
    inst_map: dict[str, Instance] = {}
    if inst_ids:
        rows = await db.execute(
            select(Instance).where(
                Instance.id.in_(inst_ids),
                Instance.deleted_at.is_(None),
            )
        )
        for i in rows.scalars().all():
            inst_map[i.id] = i

    return ApiResponse(data={
        "sessions": [
            await _admin_session_to_dict(s, user_map, inst_map)
            for s in sessions
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    })


@router.get("/admin/sessions/stats", response_model=ApiResponse[dict])
async def get_session_stats(
    db: AsyncSession = Depends(get_db),
    _admin=Depends(require_admin),
):
    """Return aggregate session stats for the admin overview."""
    stats = await workbench_service.get_session_stats(db)
    return ApiResponse(data=stats)


@router.get("/admin/sessions/{session_id}/messages", response_model=ApiResponse[dict])
async def get_session_messages(
    session_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    _admin=Depends(require_admin),
):
    """Get messages for any workbench session (admin view, no access check)."""
    session = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if session is None:
        raise NotFoundError("会话不存在", "errors.workbench.session_not_found")

    if not session.conversation_id:
        return ApiResponse(data={
            "messages": [],
            "runs": {},
            "total": 0,
            "page": page,
            "page_size": page_size,
        })

    base_q = select(WorkspaceMessage).where(
        WorkspaceMessage.conversation_id == session.conversation_id,
        WorkspaceMessage.deleted_at.is_(None),
    )

    count_q = select(func.count()).select_from(base_q.subquery())
    count_result = await db.execute(count_q)
    total = count_result.scalar() or 0

    offset = (page - 1) * page_size
    result = await db.execute(
        base_q.order_by(WorkspaceMessage.created_at.asc())
        .offset(offset).limit(page_size)
    )
    messages = result.scalars().all()

    # Collect run events for messages that have a run_id
    runs_payload: dict[str, dict] = {}
    run_ids = [m.run_id for m in messages if m.run_id]
    if run_ids:
        events_result = await db.execute(
            select(AgentRunEvent)
            .where(AgentRunEvent.run_id.in_(run_ids))
            .order_by(AgentRunEvent.run_id, AgentRunEvent.event_id.asc())
        )
        for ev in events_result.scalars().all():
            bucket = runs_payload.setdefault(ev.run_id, {"events": []})
            bucket["events"].append(ev.payload)

    return ApiResponse(data={
        "messages": [
            {
                "id": m.id,
                "sender_type": m.sender_type,
                "sender_name": m.sender_name,
                "content": m.content,
                "created_at": m.created_at.isoformat() if m.created_at else "",
                "attachments": m.attachments,
                "run_id": m.run_id,
            }
            for m in messages
        ],
        "runs": runs_payload,
        "total": total,
        "page": page,
        "page_size": page_size,
    })


@router.delete("/admin/sessions/{session_id}", response_model=ApiResponse[dict])
async def delete_session(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    _admin=Depends(require_admin),
):
    """Soft delete any workbench session (admin view, no access check)."""
    session = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if session is None:
        raise NotFoundError("会话不存在", "errors.workbench.session_not_found")
    await workbench_service.delete_workbench_session(db, session_id)
    return ApiResponse(data={"deleted": True})
