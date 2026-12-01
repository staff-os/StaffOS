"""Auth endpoints: OAuth, email/password, phone/SMS, token refresh, user info, logout, user management."""

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core import hooks
from app.core.deps import get_db, require_super_admin_dep
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.security import get_current_user_unchecked
from app.models.organization import Organization
from app.models.user import User
from app.schemas.auth import (
    AccountLoginRequest,
    ChangePasswordRequest,
    EmailLoginRequest,
    LoginResponse,
    RefreshTokenRequest,
    SmsLoginRequest,
    SmsSendRequest,
    TokenResponse,
    UserInfo,
    VerificationCodeLoginRequest,
    VerificationCodeSendRequest,
)
from app.schemas.common import ApiResponse
from app.services import auth_service

router = APIRouter()


def _client_ip(request: Request) -> str:
    """取客户端 IP，仅用于登录失败日志和 access log 对账。

    XFF 可伪造，所以直连地址始终保留：网关转发时记成 ``<xff>via<peer>``，
    排查时能区分「真实来源」和「谁转发的」。
    """
    peer = request.client.host if request.client else "-"
    xff = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return f"{xff}via{peer}" if xff and xff != peer else peer


# ── 邮箱密码 ─────────────────────────────────────────────

@router.post("/login", response_model=ApiResponse[LoginResponse])
async def email_login(
    request: Request, body: EmailLoginRequest, db: AsyncSession = Depends(get_db)
):
    """邮箱密码登录。"""
    result = await auth_service.login_with_email(
        body.email, body.password, db, _client_ip(request)
    )
    await hooks.emit("operation_audit", action="auth.login", target_type="user", target_id=result.user.id, actor_id=result.user.id, details={"method": "email"})
    return ApiResponse(data=result)


# ── 手机验证码 ───────────────────────────────────────────

@router.post("/sms/send", response_model=ApiResponse)
async def sms_send(body: SmsSendRequest):
    """发送手机验证码。"""
    result = await auth_service.send_sms_code(body.phone)
    return ApiResponse(data=result, message=result["message"])


@router.post("/sms/login", response_model=ApiResponse[LoginResponse])
async def sms_login(body: SmsLoginRequest, db: AsyncSession = Depends(get_db)):
    """手机验证码登录（自动注册）。"""
    result = await auth_service.login_with_phone(body.phone, body.code, db)
    await hooks.emit("operation_audit", action="auth.login", target_type="user", target_id=result.user.id, actor_id=result.user.id, details={"method": "sms"})
    return ApiResponse(data=result)


@router.post("/refresh", response_model=ApiResponse[TokenResponse])
async def refresh(body: RefreshTokenRequest, db: AsyncSession = Depends(get_db)):
    """刷新 Token。"""
    result = await auth_service.refresh_tokens(body.refresh_token, db)
    return ApiResponse(data=result)


@router.get("/me", response_model=ApiResponse[UserInfo])
async def me(
    current_user: User = Depends(get_current_user_unchecked),
    db: AsyncSession = Depends(get_db),
):
    """获取当前用户信息。"""
    info = UserInfo.model_validate(current_user)
    info.has_password = bool(current_user.password_hash)
    info.org_role = "admin" if current_user.role == "admin" or current_user.is_super_admin else None
    info.portal_org_role = current_user.role
    if current_user.primary_org_id:
        info.primary_org_name = await db.scalar(
            select(Organization.name).where(
                Organization.id == current_user.primary_org_id,
                Organization.deleted_at.is_(None),
            )
        )
    return ApiResponse(data=info)


@router.put("/me/password", response_model=ApiResponse)
async def change_password(
    body: ChangePasswordRequest,
    current_user: User = Depends(get_current_user_unchecked),
    db: AsyncSession = Depends(get_db),
):
    await auth_service.change_password(
        current_user.id, body.old_password, body.new_password, db,
    )
    await hooks.emit("operation_audit", action="auth.password_changed", target_type="user", target_id=current_user.id, actor_id=current_user.id, details={})
    return ApiResponse(message="密码已更新")


@router.post("/logout", response_model=ApiResponse)
async def logout(current_user: User = Depends(get_current_user_unchecked)):
    """登出（客户端清除 Token 即可，服务端无需额外操作）。"""
    await hooks.emit("operation_audit", action="auth.logout", target_type="user", target_id=current_user.id, actor_id=current_user.id, details={})
    return ApiResponse(message="已登出")


@router.get("/users", response_model=ApiResponse[list[UserInfo]])
async def list_users(
    q: str | None = Query(None, description="按名称/邮箱/手机号模糊搜索"),
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_super_admin_dep),
):
    """列出所有用户（超管），支持模糊搜索。"""
    stmt = select(User).options(selectinload(User.oauth_connections)).where(User.deleted_at.is_(None))
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                User.name.ilike(pattern),
                User.email.ilike(pattern),
                User.phone.ilike(pattern),
            )
        )
    stmt = stmt.order_by(User.created_at.desc())
    result = await db.execute(stmt)
    users = [UserInfo.model_validate(u) for u in result.scalars().all()]
    return ApiResponse(data=users)


# ── 运维人员管理 ─────────────────────────────────────────

@router.get("/staff", response_model=ApiResponse[list[UserInfo]])
async def list_staff(
    q: str | None = Query(None, description="按名称/邮箱模糊搜索"),
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_super_admin_dep),
):
    """列出运维人员（admin 角色）。"""
    stmt = select(User).options(selectinload(User.oauth_connections)).where(
        User.deleted_at.is_(None),
        or_(User.is_super_admin.is_(True), User.role == "admin"),
    )
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                User.name.ilike(pattern),
                User.email.ilike(pattern),
            )
        )
    stmt = stmt.order_by(User.created_at.desc())
    result = await db.execute(stmt)
    staff = [UserInfo.model_validate(u) for u in result.scalars().all()]
    return ApiResponse(data=staff)


@router.put("/staff/{user_id}", response_model=ApiResponse[UserInfo])
async def update_staff(
    user_id: str,
    is_super_admin: bool | None = Query(None),
    is_active: bool | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin_dep),
):
    """设置/取消超管、启用/禁用运维人员。"""
    result = await db.execute(
        select(User).options(selectinload(User.oauth_connections)).where(User.id == user_id, User.deleted_at.is_(None))
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise NotFoundError("用户不存在", "errors.auth.user_not_found_or_disabled")

    if user.id == current_user.id and is_super_admin is False:
        raise BadRequestError("不能取消自己的超管权限", "errors.auth.cannot_revoke_self_admin")

    if is_super_admin is not None:
        user.is_super_admin = is_super_admin
    if is_active is not None:
        user.is_active = is_active

    await db.commit()
    await db.refresh(user)
    await hooks.emit("operation_audit", action="auth.staff_updated", target_type="user", target_id=user_id, actor_id=current_user.id, details={"is_super_admin": user.is_super_admin, "is_active": user.is_active})
    return ApiResponse(data=UserInfo.model_validate(user))


# ── 统一认证端点 ──────────────────────────────────────────


@router.post("/account-login", response_model=ApiResponse[LoginResponse])
async def account_login(
    request: Request,
    body: AccountLoginRequest,
    db: AsyncSession = Depends(get_db),
):
    result = await auth_service.login_with_account(
        body.account, body.password, db, _client_ip(request)
    )
    await hooks.emit("operation_audit", action="auth.login", target_type="user", target_id=result.user.id, actor_id=result.user.id, details={"method": "account"})
    return ApiResponse(data=result)


@router.post("/verification-code/send", response_model=ApiResponse)
async def send_verification_code(
    body: VerificationCodeSendRequest,
    db: AsyncSession = Depends(get_db),
):
    result = await auth_service.send_verification_code(body.account, db)
    return ApiResponse(data=result)


@router.post("/verification-code/login", response_model=ApiResponse[LoginResponse])
async def verification_code_login(
    request: Request,
    body: VerificationCodeLoginRequest,
    db: AsyncSession = Depends(get_db),
):
    result = await auth_service.login_with_verification_code(
        body.account, body.code, db, _client_ip(request)
    )
    await hooks.emit("operation_audit", action="auth.login", target_type="user", target_id=result.user.id, actor_id=result.user.id, details={"method": "verification_code"})
    return ApiResponse(data=result)
