"""User admin API — 管理端账号维护。

整条路由都要求管理员（require_admin 由 router.py 注入）。超管专属的动作
（设置/取消超管）在处理函数里单独校验。

与 `/auth/users`、`/auth/staff` 的分工：那两个是既有的轻量只读端点，供项目成员
选择器等处使用，保持不动；这里是完整的账号档案维护。
"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import hooks
from app.core.deps import get_db, require_admin
from app.core.exceptions import ForbiddenError, NotFoundError
from app.models.user import User
from app.schemas.common import ApiResponse, PaginatedResponse, Pagination
from app.schemas.user_admin import (
    ResetPasswordRequest,
    ResetPasswordResult,
    SuperAdminUpdate,
    UserAdminInfo,
    UserCreate,
    UserOrgAssign,
    UserUpdate,
)
from app.services import organization_service as org_svc, user_admin_service as svc

router = APIRouter()


async def _get_user_in_scope(db: AsyncSession, user_id: str, actor: User) -> User:
    """取目标用户，并确认它落在操作者的机构可见范围内。

    可见规则与 ``user_admin_service._apply_user_scope`` 保持一致：超管不限，
    尚未分配机构的账号对所有管理员可见。
    """
    user = await svc.get_user(db, user_id)
    scope_paths = await org_svc.resolve_scope_paths(db, actor)
    if scope_paths is None:
        return user
    paths = [org.path for org in user.organizations]
    if not paths:
        return user
    if not any(path.startswith(p) for path in paths for p in scope_paths):
        raise NotFoundError("用户不存在", "errors.auth.user_not_found_or_disabled")
    return user


@router.get("", response_model=PaginatedResponse)
async def list_users(
    keyword: str | None = Query(None, description="按姓名/账号/邮箱/手机号/工号模糊搜索"),
    org_id: str | None = Query(None, description="按机构筛选"),
    include_sub_orgs: bool = Query(True, description="按机构筛选时是否含下级机构"),
    is_active: bool | None = Query(None),
    role: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    scope_paths = await org_svc.resolve_scope_paths(db, current_user)
    users, total = await svc.list_users(
        db,
        keyword=keyword, org_id=org_id, include_sub_orgs=include_sub_orgs,
        is_active=is_active, role=role, scope_paths=scope_paths,
        page=page, page_size=page_size,
    )
    return PaginatedResponse(
        data=[UserAdminInfo.model_validate(u) for u in users],
        pagination=Pagination(page=page, page_size=page_size, total=total),
    )


@router.get("/{user_id}", response_model=ApiResponse[UserAdminInfo])
async def get_user(
    user_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    user = await _get_user_in_scope(db, user_id, current_user)
    return ApiResponse(data=UserAdminInfo.model_validate(user))


@router.post("", response_model=ApiResponse[UserAdminInfo])
async def create_user(
    body: UserCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    user = await svc.create_user(
        db,
        name=body.name, username=body.username, password=body.password,
        email=body.email, phone=body.phone, role=body.role,
        employee_no=body.employee_no, job_title=body.job_title,
        primary_org_id=body.primary_org_id,
        organization_ids=body.organization_ids,
        must_change_password=body.must_change_password,
    )
    await hooks.emit(
        "operation_audit", action="user.created", target_type="user",
        target_id=user.id, actor_id=current_user.id,
        details={"username": user.username, "role": user.role},
    )
    return ApiResponse(data=UserAdminInfo.model_validate(user))


@router.patch("/{user_id}", response_model=ApiResponse[UserAdminInfo])
async def update_user(
    user_id: str,
    body: UserUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    user = await _get_user_in_scope(db, user_id, current_user)
    user = await svc.update_user(
        db, user,
        name=body.name, email=body.email, phone=body.phone,
        employee_no=body.employee_no, job_title=body.job_title,
        role=body.role, is_active=body.is_active,
    )
    await hooks.emit(
        "operation_audit", action="user.updated", target_type="user",
        target_id=user.id, actor_id=current_user.id,
        details=body.model_dump(exclude_unset=True),
    )
    return ApiResponse(data=UserAdminInfo.model_validate(user))


@router.put("/{user_id}/organizations", response_model=ApiResponse[UserAdminInfo])
async def assign_organizations(
    user_id: str,
    body: UserOrgAssign,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    user = await _get_user_in_scope(db, user_id, current_user)
    user = await svc.assign_organizations(
        db, user,
        primary_org_id=body.primary_org_id,
        organization_ids=body.organization_ids,
    )
    await hooks.emit(
        "operation_audit", action="user.organizations_updated", target_type="user",
        target_id=user.id, actor_id=current_user.id,
        details={
            "primary_org_id": body.primary_org_id,
            "organization_ids": body.organization_ids,
        },
    )
    return ApiResponse(data=UserAdminInfo.model_validate(user))


@router.post("/{user_id}/reset-password", response_model=ApiResponse[ResetPasswordResult])
async def reset_password(
    user_id: str,
    body: ResetPasswordRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """重置密码并返回明文，供管理员转交。用户下次登录必须改密。"""
    user = await _get_user_in_scope(db, user_id, current_user)
    password = await svc.reset_password(db, user, body.new_password)
    await hooks.emit(
        "operation_audit", action="user.password_reset", target_type="user",
        target_id=user.id, actor_id=current_user.id, details={},
    )
    return ApiResponse(data=ResetPasswordResult(password=password))


@router.put("/{user_id}/super-admin", response_model=ApiResponse[UserAdminInfo])
async def set_super_admin(
    user_id: str,
    body: SuperAdminUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """设置/取消超管，仅超管本人可操作。"""
    if not current_user.is_super_admin:
        raise ForbiddenError("仅限平台管理员操作", "errors.auth.super_admin_required")
    user = await _get_user_in_scope(db, user_id, current_user)
    user = await svc.set_super_admin(db, user, body.is_super_admin, current_user)
    await hooks.emit(
        "operation_audit", action="user.super_admin_updated", target_type="user",
        target_id=user.id, actor_id=current_user.id,
        details={"is_super_admin": body.is_super_admin},
    )
    return ApiResponse(data=UserAdminInfo.model_validate(user))


@router.delete("/{user_id}", response_model=ApiResponse)
async def delete_user(
    user_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    user = await _get_user_in_scope(db, user_id, current_user)
    username = user.username
    await svc.delete_user(db, user, current_user)
    await hooks.emit(
        "operation_audit", action="user.deleted", target_type="user",
        target_id=user_id, actor_id=current_user.id, details={"username": username},
    )
    return ApiResponse(message="用户已删除")
