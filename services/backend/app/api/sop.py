"""SOP API routes — CRUD, publish, install, preview, instance query."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import _get_current_user_or_agent_dep, get_db
from app.core.security import get_auth_actor, get_current_user
from app.models.instance_member import InstanceRole
from app.models.user import User
from app.schemas.common import ApiResponse, PaginatedResponse, Pagination
from app.schemas.sop import (
    InstanceSopItem,
    SopCreateRequest,
    SopInstallRequest,
    SopPreviewResponse,
    SopUpdateRequest,
)
from app.services import sop_service

logger = logging.getLogger(__name__)
router = APIRouter()


async def _ensure_instance_role(
    instance_id: str,
    user: User | None,
    min_role: InstanceRole,
    db: AsyncSession,
) -> None:
    """实例级资源的成员鉴权（与 skills.py 中一致）。"""
    from app.services import instance_member_service

    actor = get_auth_actor()
    if actor and actor.actor_type == "agent":
        return
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error_code": 40320,
                "message_key": "errors.instance.no_access",
                "message": "您没有该实例的访问权限",
            },
        )
    await instance_member_service.check_instance_access(
        instance_id, user, min_role, db
    )


def _ensure_agent_instance_access(instance_id: str) -> None:
    actor = get_auth_actor()
    if actor and actor.actor_type == "agent" and actor.actor_id != instance_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error_code": 40320,
                "message_key": "errors.instance.agent_access_forbidden",
                "message": "Agent 只能访问自己的实例",
            },
        )


@router.post("/sops")
async def create_sop(
    req: SopCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create a new SOP with nodes and edges."""
    result = await sop_service.create_sop(db, req, user_id=current_user.id)
    return ApiResponse(data=result)


@router.get("/sops")
async def list_sops(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: str | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List SOPs with pagination."""
    items, total = await sop_service.list_sops(
        db, page=page, page_size=page_size, status=status
    )
    return PaginatedResponse(
        data=items,
        pagination=Pagination(page=page, page_size=page_size, total=total),
    )


@router.get("/sops/{sop_id}")
async def get_sop(
    sop_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get SOP detail with nodes and edges."""
    result = await sop_service.get_sop(db, sop_id)
    return ApiResponse(data=result)


@router.put("/sops/{sop_id}")
async def update_sop(
    sop_id: str,
    req: SopUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update a SOP — full replace of nodes and edges."""
    result = await sop_service.update_sop(db, sop_id, req)
    return ApiResponse(data=result)


@router.delete("/sops/{sop_id}")
async def delete_sop(
    sop_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Soft delete a SOP and its children + compiled skill."""
    await sop_service.soft_delete_sop(db, sop_id)
    return ApiResponse(data={"deleted": True})


@router.post("/sops/{sop_id}/publish")
async def publish_sop(
    sop_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Publish a SOP — triggers compilation to SKILL.md."""
    result = await sop_service.publish_sop(db, sop_id)
    return ApiResponse(data=result)


@router.post("/sops/{sop_id}/install")
async def install_sop(
    sop_id: str,
    req: SopInstallRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Install a SOP's compiled skill to an instance."""
    result = await sop_service.install_sop_to_instance(
        db, sop_id, req.instance_id
    )
    return ApiResponse(data=result)


@router.get("/sops/{sop_id}/preview")
async def preview_sop(
    sop_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Preview the compiled SKILL.md without persisting."""
    skill_md, short_desc = await sop_service.preview_sop(db, sop_id)
    return ApiResponse(data=SopPreviewResponse(
        skill_md=skill_md,
        short_description=short_desc,
    ))


@router.get("/instances/{instance_id}/sops")
async def list_instance_sops(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_or_agent_dep()),
):
    """List SOPs installed on an instance."""
    _ensure_agent_instance_access(instance_id)
    await _ensure_instance_role(instance_id, current_user, InstanceRole.guest, db)
    items = await sop_service.list_instance_sops(db, instance_id)
    return ApiResponse(data=[InstanceSopItem(**item) for item in items])
