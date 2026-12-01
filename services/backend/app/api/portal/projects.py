"""Project API routes — 项目（工作空间）维护。

项目是资源隔离边界，日常在工作台左上角切换，增删改查在管理端进行。
资源归属由资源自身的 project_id 表达，这里不再提供手动关联端点。

项目级 RBAC：get_current_project 解析 (user, project, role)。
- 读：项目成员、默认项目对所有登录用户开放（管理员与超管直通）。
- 写（决策/交付物）：owner/admin/member。
- 项目 PATCH/DELETE 与成员管理：管理员或项目 owner/admin。
- 生命周期：archived 完全只读（service 层统一校验）。
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import (
    _get_current_user_dep,
    get_current_project,
    get_db,
    require_project_admin,
)
from app.schemas.common import ApiResponse, PaginatedResponse, Pagination
from app.schemas.project import (
    ProjectCreate,
    ProjectDecisionCreate,
    ProjectDeliverableCreate,
    ProjectMemberCreate,
    ProjectMemberUpdate,
    ProjectUpdate,
)
from app.services import project_service as svc

router = APIRouter()

PROJECT_WRITE_ROLES = ("owner", "admin", "member")
PROJECT_ADMIN_ROLES = ("owner", "admin")


def _require_project_role(
    role: str | None,
    allowed: tuple[str, ...],
    message_key: str,
    message: str,
) -> None:
    """项目角色门槛校验；平台管理员不自动获得项目写权限。"""
    if role not in allowed:
        raise HTTPException(
            status_code=403,
            detail={
                "error_code": 40340,
                "message_key": message_key,
                "message": message,
            },
        )


# ── Project CRUD ─────────────────────────────────────────


@router.get("", response_model=PaginatedResponse)
async def list_projects(
    status: str | None = Query(None),
    keyword: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user=Depends(_get_current_user_dep()),
):
    """列出可见项目：管理员看全部，普通成员看默认项目 + 自己参与的。

    这是切换器的数据源，顺带补齐缺失的默认项目，保证总有落脚点。
    """
    await svc.ensure_default_project(db, user.id)
    await db.commit()
    items, total = await svc.list_projects(
        db, user_id=user.id,
        is_org_admin=(user.role == "admin" or user.is_super_admin),
        status=status, keyword=keyword,
        page=page, page_size=page_size,
    )
    return PaginatedResponse(
        data=items,
        pagination=Pagination(page=page, page_size=page_size, total=total),
    )


@router.post("", response_model=ApiResponse)
async def create_project(
    body: ProjectCreate,
    db: AsyncSession = Depends(get_db),
    user=Depends(_get_current_user_dep()),
):
    """创建项目（创建者成为 owner）。"""
    data = await svc.create_project(
        db, user_id=user.id,
        title=body.title, description=body.description,
        objective=body.objective, workspace_id=body.workspace_id,
        owner_id=body.owner_id,
    )
    await db.commit()
    data["my_role"] = "owner"
    return ApiResponse(data=data)


@router.get("/{project_id}", response_model=ApiResponse)
async def get_project(
    project_id: str,
    db: AsyncSession = Depends(get_db),
    ctx=Depends(get_current_project),
):
    """获取项目详情。"""
    _user, _project, _role = ctx
    data = await svc.get_project(db, project_id)
    data["my_role"] = _role
    return ApiResponse(data=data)


@router.patch("/{project_id}", response_model=ApiResponse)
async def update_project(
    project_id: str,
    body: ProjectUpdate,
    db: AsyncSession = Depends(get_db),
    ctx=Depends(get_current_project),
    admin=Depends(require_project_admin),
):
    """更新项目（admin+）。"""
    updates = body.model_dump(exclude_unset=True)
    data = await svc.update_project(db, project_id, **updates)
    await db.commit()
    return ApiResponse(data=data)


@router.delete("/{project_id}", response_model=ApiResponse)
async def delete_project(
    project_id: str,
    db: AsyncSession = Depends(get_db),
    ctx=Depends(get_current_project),
    admin=Depends(require_project_admin),
):
    """删除项目（软删除，admin+）。"""
    await svc.delete_project(db, project_id)
    await db.commit()
    return ApiResponse(message="项目已删除")


# ── Project Overview ─────────────────────────────────────


@router.get("/{project_id}/overview", response_model=ApiResponse)
async def get_project_overview(
    project_id: str,
    db: AsyncSession = Depends(get_db),
    ctx=Depends(get_current_project),
):
    """项目只读概览：基础信息 + 名下资源清单（管理端查看用）。"""
    _user, _project, role = ctx
    data = await svc.project_overview(db, project_id)
    data["my_role"] = role
    return ApiResponse(data=data)


# ── Project Decisions ────────────────────────────────────


@router.get("/{project_id}/decisions", response_model=ApiResponse)
async def list_project_decisions(
    project_id: str,
    db: AsyncSession = Depends(get_db),
    ctx=Depends(get_current_project),
):
    """列出项目决策记录。"""
    data = await svc.list_project_decisions(db, project_id)
    return ApiResponse(data=data)


@router.post("/{project_id}/decisions", response_model=ApiResponse)
async def add_project_decision(
    project_id: str,
    body: ProjectDecisionCreate,
    db: AsyncSession = Depends(get_db),
    ctx=Depends(get_current_project),
):
    """添加项目决策记录（member+）。"""
    _user, _project, role = ctx
    _require_project_role(
        role, PROJECT_WRITE_ROLES,
        "errors.project.member_required", "仅项目成员可执行此操作",
    )
    data = await svc.add_project_decision(
        db, project_id=project_id,
        content=body.content, decided_by=body.decided_by,
        decided_by_type=body.decided_by_type,
        source_session_id=body.source_session_id,
        source_message_id=body.source_message_id,
    )
    await db.commit()
    return ApiResponse(data=data)


@router.delete("/{project_id}/decisions/{decision_id}", response_model=ApiResponse)
async def delete_project_decision(
    project_id: str,
    decision_id: str,
    db: AsyncSession = Depends(get_db),
    ctx=Depends(get_current_project),
):
    """删除项目决策记录（member+）。"""
    _user, _project, role = ctx
    _require_project_role(
        role, PROJECT_WRITE_ROLES,
        "errors.project.member_required", "仅项目成员可执行此操作",
    )
    await svc.delete_project_decision(db, decision_id)
    await db.commit()
    return ApiResponse(message="决策记录已删除")


# ── Project Deliverables ─────────────────────────────────


@router.get("/{project_id}/deliverables", response_model=ApiResponse)
async def list_project_deliverables(
    project_id: str,
    db: AsyncSession = Depends(get_db),
    ctx=Depends(get_current_project),
):
    """列出项目交付物。"""
    data = await svc.list_project_deliverables(db, project_id)
    return ApiResponse(data=data)


@router.post("/{project_id}/deliverables", response_model=ApiResponse)
async def add_project_deliverable(
    project_id: str,
    body: ProjectDeliverableCreate,
    db: AsyncSession = Depends(get_db),
    ctx=Depends(get_current_project),
):
    """添加项目交付物（member+）。"""
    _user, _project, role = ctx
    _require_project_role(
        role, PROJECT_WRITE_ROLES,
        "errors.project.member_required", "仅项目成员可执行此操作",
    )
    data = await svc.add_project_deliverable(
        db, project_id=project_id,
        name=body.name, kind=body.kind,
        storage_key=body.storage_key, content=body.content,
        url=body.url, source_session_id=body.source_session_id,
    )
    await db.commit()
    return ApiResponse(data=data)


@router.delete("/{project_id}/deliverables/{deliverable_id}", response_model=ApiResponse)
async def delete_project_deliverable(
    project_id: str,
    deliverable_id: str,
    db: AsyncSession = Depends(get_db),
    ctx=Depends(get_current_project),
):
    """删除项目交付物（member+）。"""
    _user, _project, role = ctx
    _require_project_role(
        role, PROJECT_WRITE_ROLES,
        "errors.project.member_required", "仅项目成员可执行此操作",
    )
    await svc.delete_project_deliverable(db, deliverable_id)
    await db.commit()
    return ApiResponse(message="交付物已删除")


# ── Project Members ──────────────────────────────────────


@router.get("/{project_id}/members", response_model=ApiResponse)
async def list_project_members(
    project_id: str,
    db: AsyncSession = Depends(get_db),
    ctx=Depends(get_current_project),
):
    """列出项目成员。"""
    data = await svc.list_project_members(db, project_id)
    return ApiResponse(data=data)


@router.post("/{project_id}/members", response_model=ApiResponse)
async def add_project_member(
    project_id: str,
    body: ProjectMemberCreate,
    db: AsyncSession = Depends(get_db),
    ctx=Depends(get_current_project),
    admin=Depends(require_project_admin),
):
    """添加项目成员（admin+）。"""
    data = await svc.add_project_member(
        db, project_id=project_id,
        user_id=body.user_id, role=body.role,
    )
    await db.commit()
    return ApiResponse(data=data)


@router.patch("/{project_id}/members/{user_id}", response_model=ApiResponse)
async def update_project_member(
    project_id: str,
    user_id: str,
    body: ProjectMemberUpdate,
    db: AsyncSession = Depends(get_db),
    ctx=Depends(get_current_project),
    admin=Depends(require_project_admin),
):
    """更新成员角色（admin+；owner 不可降级）。"""
    data = await svc.update_project_member(
        db, project_id=project_id,
        user_id=user_id, role=body.role,
    )
    await db.commit()
    return ApiResponse(data=data)


@router.delete("/{project_id}/members/{user_id}", response_model=ApiResponse)
async def remove_project_member(
    project_id: str,
    user_id: str,
    db: AsyncSession = Depends(get_db),
    ctx=Depends(get_current_project),
    admin=Depends(require_project_admin),
):
    """移除项目成员（admin+；owner 不可移除）。"""
    await svc.remove_project_member(db, project_id, user_id)
    await db.commit()
    return ApiResponse(message="成员已移除")
