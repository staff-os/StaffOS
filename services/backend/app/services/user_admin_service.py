"""User admin service — 管理端的账号维护与机构归属。

账号字段对齐 ebp `SysUser`：``username`` / ``name`` / ``email`` / ``phone`` /
``employee_no`` / ``job_title`` / ``is_active`` 分别对应 userName / realName /
email / tel / empNo / jobs / isValid。角色沿用本项目的 ``role`` + ``is_super_admin``，
不引入 ebp 的 SysRole 体系。

外部权威源（``source != 'local'``）托管的账号，身份字段与机构归属一律不接受本地
修改 —— 这些字段的唯一写入口是 ``app.services.identity_sync``，本地只保留启用/
禁用与平台角色这类本系统自己的属性。
"""

import logging
import secrets

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.models.organization import Organization
from app.models.user import USER_SOURCE_LOCAL, User, UserRole
from app.models.user_organization import UserOrganization

logger = logging.getLogger(__name__)


def _hash_password(password: str) -> str:
    """复用登录侧的 PBKDF2 实现。

    延迟导入：auth_service → core.security → core.deps 这条链上有既有的循环引用，
    模块级导入会在本模块被先加载时炸掉（seed.py 同样这么绕）。
    """
    from app.services.auth_service import _hash_password as _impl

    return _impl(password)

ASSIGNABLE_ROLES = frozenset({UserRole.admin.value, UserRole.user.value})


def _with_orgs(stmt: Select) -> Select:
    """账号列表/详情统一带出机构，避免序列化时触发惰性加载。"""
    return stmt.options(
        selectinload(User.primary_org),
        selectinload(User.organizations),
        selectinload(User.oauth_connections),
    )


# ── 查询 ──────────────────────────────────────────────────


async def get_user(db: AsyncSession, user_id: str) -> User:
    user = await db.scalar(
        _with_orgs(select(User)).where(User.id == user_id, User.deleted_at.is_(None))
    )
    if user is None:
        raise NotFoundError("用户不存在", "errors.auth.user_not_found_or_disabled")
    return user


def _has_any_org() -> object:
    """「该用户有机构归属」的 EXISTS 条件。"""
    return (
        select(UserOrganization.id)
        .where(
            UserOrganization.user_id == User.id,
            UserOrganization.deleted_at.is_(None),
        )
        .exists()
    )


def _apply_user_scope(stmt: Select, scope_paths: list[str] | None) -> Select:
    """按机构可见范围收敛用户查询。

    范围内的用户 = 归属机构落在任一 scope path 前缀下的用户。超管（scope 为 None）
    不限。**尚未分配机构的账号对所有管理员可见** —— 否则刚建完还没挂机构的人就
    立刻从创建者视野里消失。
    """
    if scope_paths is None:
        return stmt
    if not scope_paths:
        return stmt.where(~_has_any_org())
    visible_org_ids = (
        select(Organization.id)
        .where(
            Organization.deleted_at.is_(None),
            or_(*[Organization.path.like(f"{p}%") for p in scope_paths]),
        )
        .scalar_subquery()
    )
    in_scope = (
        select(UserOrganization.id)
        .where(
            UserOrganization.user_id == User.id,
            UserOrganization.deleted_at.is_(None),
            UserOrganization.organization_id.in_(visible_org_ids),
        )
        .exists()
    )
    return stmt.where(or_(in_scope, ~_has_any_org()))


async def list_users(
    db: AsyncSession,
    *,
    keyword: str | None = None,
    org_id: str | None = None,
    include_sub_orgs: bool = True,
    is_active: bool | None = None,
    role: str | None = None,
    scope_paths: list[str] | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[User], int]:
    """分页列出用户，返回 (用户, 总数)。"""
    stmt = select(User).where(User.deleted_at.is_(None))
    stmt = _apply_user_scope(stmt, scope_paths)

    if keyword and keyword.strip():
        pattern = f"%{keyword.strip()}%"
        stmt = stmt.where(
            or_(
                User.name.ilike(pattern),
                User.username.ilike(pattern),
                User.email.ilike(pattern),
                User.phone.ilike(pattern),
                User.employee_no.ilike(pattern),
            )
        )
    if org_id:
        stmt = stmt.where(await _org_member_condition(db, org_id, include_sub_orgs))
    if is_active is not None:
        stmt = stmt.where(User.is_active.is_(is_active))
    if role:
        stmt = stmt.where(User.role == role)

    total = await db.scalar(
        select(func.count()).select_from(stmt.order_by(None).subquery())
    ) or 0

    rows = await db.execute(
        _with_orgs(stmt)
        .order_by(User.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return list(rows.scalars().unique().all()), total


async def _org_member_condition(db: AsyncSession, org_id: str, include_sub_orgs: bool):
    """构造「隶属于该机构（可含下级）」的 EXISTS 条件。"""
    org = await db.scalar(
        select(Organization).where(
            Organization.id == org_id,
            Organization.deleted_at.is_(None),
        )
    )
    if org is None:
        raise NotFoundError("机构不存在", "errors.org.not_found")

    org_ids = select(Organization.id).where(Organization.deleted_at.is_(None))
    if include_sub_orgs:
        org_ids = org_ids.where(Organization.path.like(f"{org.path}%"))
    else:
        org_ids = org_ids.where(Organization.id == org.id)

    return (
        select(UserOrganization.id)
        .where(
            UserOrganization.user_id == User.id,
            UserOrganization.deleted_at.is_(None),
            UserOrganization.organization_id.in_(org_ids.scalar_subquery()),
        )
        .exists()
    )


# ── 写入 ──────────────────────────────────────────────────


async def _assert_identity_available(
    db: AsyncSession,
    *,
    username: str | None,
    email: str | None,
    phone: str | None,
    exclude_user_id: str | None = None,
) -> None:
    """校验账号/邮箱/手机号未被占用。"""
    checks = [
        (User.username, username, "该账号已存在", "errors.user.username_taken"),
        (User.email, email, "该邮箱已被使用", "errors.user.email_taken"),
        (User.phone, phone, "该手机号已被使用", "errors.user.phone_taken"),
    ]
    for column, value, message, message_key in checks:
        if not value:
            continue
        stmt = select(User.id).where(column == value, User.deleted_at.is_(None))
        if exclude_user_id:
            stmt = stmt.where(User.id != exclude_user_id)
        if await db.scalar(stmt.limit(1)):
            raise ConflictError(message, message_key)


async def create_user(
    db: AsyncSession,
    *,
    name: str,
    username: str,
    password: str,
    email: str | None = None,
    phone: str | None = None,
    role: str = UserRole.user.value,
    employee_no: str | None = None,
    job_title: str | None = None,
    primary_org_id: str | None = None,
    organization_ids: list[str] | None = None,
    must_change_password: bool = True,
) -> User:
    """新建本地账号。密码复用 auth_service 的 PBKDF2 实现。"""
    if not name.strip() or not username.strip():
        raise BadRequestError("姓名与账号不能为空", "errors.user.name_and_username_required")
    if len(password) < 6:
        raise BadRequestError("密码至少 6 位", "errors.auth.password_too_short")
    if role not in ASSIGNABLE_ROLES:
        raise BadRequestError("角色不合法", "errors.user.role_invalid")

    username = username.strip()
    await _assert_identity_available(db, username=username, email=email, phone=phone)

    user = User(
        name=name.strip(),
        username=username,
        email=email or None,
        phone=phone or None,
        role=role,
        employee_no=employee_no,
        job_title=job_title,
        password_hash=_hash_password(password),
        must_change_password=must_change_password,
        is_active=True,
        source=USER_SOURCE_LOCAL,
    )
    db.add(user)
    await db.flush()

    await _replace_organizations(db, user, primary_org_id, organization_ids or [])
    await db.commit()
    return await get_user(db, user.id)


async def update_user(
    db: AsyncSession,
    user: User,
    *,
    name: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    employee_no: str | None = None,
    job_title: str | None = None,
    role: str | None = None,
    is_active: bool | None = None,
) -> User:
    """更新账号。外部托管账号只允许改本系统自己的属性（启用状态、平台角色）。"""
    identity_changed = any(
        v is not None for v in (name, email, phone, employee_no, job_title)
    )
    if user.is_externally_managed and identity_changed:
        raise BadRequestError(
            "该账号由外部系统同步维护，身份信息不可在本地修改",
            "errors.user.externally_managed",
        )

    if email is not None or phone is not None:
        await _assert_identity_available(
            db, username=None, email=email or None, phone=phone or None,
            exclude_user_id=user.id,
        )

    if name is not None:
        if not name.strip():
            raise BadRequestError("姓名不能为空", "errors.user.name_and_username_required")
        user.name = name.strip()
    if email is not None:
        user.email = email or None
    if phone is not None:
        user.phone = phone or None
    if employee_no is not None:
        user.employee_no = employee_no or None
    if job_title is not None:
        user.job_title = job_title or None
    if role is not None:
        if role not in ASSIGNABLE_ROLES:
            raise BadRequestError("角色不合法", "errors.user.role_invalid")
        user.role = role
    if is_active is not None:
        user.is_active = is_active

    await db.commit()
    return await get_user(db, user.id)


async def reset_password(
    db: AsyncSession, user: User, new_password: str | None = None,
) -> str:
    """重置密码，返回明文供管理员转交；不传则随机生成。"""
    if user.is_externally_managed:
        raise BadRequestError(
            "该账号由外部系统同步维护，密码请在源系统重置",
            "errors.user.externally_managed",
        )
    password = new_password or secrets.token_urlsafe(9)
    if len(password) < 6:
        raise BadRequestError("密码至少 6 位", "errors.auth.password_too_short")

    user.password_hash = _hash_password(password)
    user.must_change_password = True
    await db.commit()
    return password


async def _replace_organizations(
    db: AsyncSession,
    user: User,
    primary_org_id: str | None,
    organization_ids: list[str],
) -> None:
    """整体替换用户的机构归属。主机构也会在关联表留一条，按机构查人只查一处。"""
    target_ids = {oid for oid in organization_ids if oid}
    if primary_org_id:
        target_ids.add(primary_org_id)

    if target_ids:
        found = await db.execute(
            select(Organization.id).where(
                Organization.id.in_(target_ids),
                Organization.deleted_at.is_(None),
            )
        )
        missing = target_ids - set(found.scalars().all())
        if missing:
            raise NotFoundError("机构不存在", "errors.org.not_found")

    existing = list((await db.execute(
        select(UserOrganization).where(
            UserOrganization.user_id == user.id,
            UserOrganization.deleted_at.is_(None),
        )
    )).scalars().all())

    for link in existing:
        if link.organization_id not in target_ids:
            link.soft_delete()
    kept = {link.organization_id for link in existing if link.organization_id in target_ids}
    for org_id in target_ids - kept:
        db.add(UserOrganization(user_id=user.id, organization_id=org_id))

    user.primary_org_id = primary_org_id or None


async def assign_organizations(
    db: AsyncSession,
    user: User,
    *,
    primary_org_id: str | None,
    organization_ids: list[str],
) -> User:
    """设置用户的主机构与全部机构归属。"""
    if user.is_externally_managed:
        raise BadRequestError(
            "该账号的机构归属由外部系统同步维护，不可在本地修改",
            "errors.user.externally_managed",
        )
    await _replace_organizations(db, user, primary_org_id, organization_ids)
    await db.commit()
    return await get_user(db, user.id)


async def set_super_admin(
    db: AsyncSession, user: User, is_super_admin: bool, actor: User,
) -> User:
    """设置/取消超管。不能取消自己，也不能取消最后一个超管。"""
    if user.id == actor.id and not is_super_admin:
        raise BadRequestError("不能取消自己的超管权限", "errors.auth.cannot_revoke_self_admin")
    if not is_super_admin:
        await _assert_not_last_super_admin(db, user)

    user.is_super_admin = is_super_admin
    await db.commit()
    return await get_user(db, user.id)


async def _assert_not_last_super_admin(db: AsyncSession, user: User) -> None:
    if not user.is_super_admin:
        return
    remaining = await db.scalar(
        select(func.count()).select_from(User).where(
            User.is_super_admin.is_(True),
            User.deleted_at.is_(None),
            User.id != user.id,
        )
    )
    if not remaining:
        raise BadRequestError("必须保留至少一个超管", "errors.user.last_super_admin")


async def delete_user(db: AsyncSession, user: User, actor: User) -> None:
    """软删账号，并断开机构归属。"""
    if user.id == actor.id:
        raise BadRequestError("不能删除自己的账号", "errors.user.cannot_delete_self")
    await _assert_not_last_super_admin(db, user)

    links = await db.execute(
        select(UserOrganization).where(
            UserOrganization.user_id == user.id,
            UserOrganization.deleted_at.is_(None),
        )
    )
    for link in links.scalars().all():
        link.soft_delete()

    user.is_active = False
    user.soft_delete()
    await db.commit()
