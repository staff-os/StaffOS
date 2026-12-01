"""Instance member service: permission checks, list filtering, member CRUD."""

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.models.base import not_deleted
from app.models.instance import Instance
from app.models.instance_member import (
    ASSIGNABLE_INSTANCE_ROLES,
    INSTANCE_ROLE_LEVEL,
    InstanceMember,
    InstanceRole,
)
from app.models.user import User

logger = logging.getLogger(__name__)


async def _is_admin(user: User) -> bool:
    """Check if user has admin role."""
    return user.role == "admin" or user.is_super_admin


async def check_instance_access(
    instance_id: str,
    user: User,
    min_role: InstanceRole,
    db: AsyncSession,
) -> InstanceMember | None:
    """Check that *user* has at least *min_role* on the instance.

    Returns the InstanceMember row when permission comes from membership,
    or None when bypassed by admin status or by the shared-visibility
    guest tier.
    Raises ForbiddenError / NotFoundError.
    """
    instance = (await db.execute(
        select(Instance).where(Instance.id == instance_id, not_deleted(Instance))
    )).scalar_one_or_none()
    if not instance:
        raise NotFoundError("实例不存在", "errors.instance.not_found")

    if await _is_admin(user):
        return None

    member = (await db.execute(
        select(InstanceMember).where(
            InstanceMember.instance_id == instance_id,
            InstanceMember.user_id == user.id,
            not_deleted(InstanceMember),
        )
    )).scalar_one_or_none()

    if not member:
        # 实例开启全局共享后，所有登录用户隐式获得 guest：只够读智能体本身的
        # 配置与发起对话，运维面（env_vars/日志/备份…）仍要求 viewer 以上。
        if await _has_shared_guest_access(instance, user.id, db):
            if INSTANCE_ROLE_LEVEL[InstanceRole.guest] >= INSTANCE_ROLE_LEVEL[min_role]:
                return None
            raise ForbiddenError("权限不足", "errors.instance.insufficient_role")
        raise ForbiddenError("您没有该实例的访问权限", "errors.instance.no_access")

    if INSTANCE_ROLE_LEVEL.get(member.role, 0) < INSTANCE_ROLE_LEVEL[min_role]:
        raise ForbiddenError("权限不足", "errors.instance.insufficient_role")

    return member


async def check_instance_visible(
    instance_id: str, user: User, db: AsyncSession,
) -> None:
    """确认 *user* 能看到该 AI 员工，看不到则抛 Forbidden / NotFound。

    可见性口径与 ``workbench_service.list_bindable_instances`` 一一对应：
    实例成员、全局共享（guest）。凡是「列表能看到就该能做」的操作都走这里。
    """
    await check_instance_access(instance_id, user, InstanceRole.guest, db)


async def _has_shared_guest_access(
    instance: Instance, user_id: str, db: AsyncSession,
) -> bool:
    """实例是否对该用户开放了「全局共享」的 guest 访问。

    单租户下没有组织边界，``agent_visibility='global'`` 就是对所有登录用户开放。
    口径必须与 ``apply_accessible_filter`` 一致 —— 那边判 ``'global'``，这边跟着
    判 ``'global'``，否则会出现「列表里看得到、点进去 403」。
    平台执行器不走这条：它在 ``apply_accessible_filter`` 就被排除，按 id 的运维
    端点另有管理员校验。
    """
    return instance.agent_visibility == "global"


async def get_user_instance_role(
    instance_id: str, user: User, db: AsyncSession
) -> str | None:
    """Return the effective role string for user on instance, or None."""
    instance = (await db.execute(
        select(Instance).where(Instance.id == instance_id, not_deleted(Instance))
    )).scalar_one_or_none()
    if not instance:
        return None

    if await _is_admin(user):
        return InstanceRole.admin

    member = (await db.execute(
        select(InstanceMember).where(
            InstanceMember.instance_id == instance_id,
            InstanceMember.user_id == user.id,
            not_deleted(InstanceMember),
        )
    )).scalar_one_or_none()
    if member:
        return member.role
    if await _has_shared_guest_access(instance, user.id, db):
        return InstanceRole.guest
    return None


def apply_accessible_filter(query, user_id: str, db: AsyncSession):
    """Add a WHERE clause so only instances the user can access are returned.

    Admins see everything; others see instances they are a member of,
    plus instances shared globally (agent_visibility='global').

    平台兜底执行器与内置智能体宿主一律排除 —— 它们是平台设施，不是谁的 AI 员工
    （宿主更是只有壳没有身份：里面每个 agent 都是一个独立实例，宿主自己不干活）。
    这里是唯一收口点：``GET /instances``（AI 员工列表）与
    ``workbench_service.list_bindable_instances``（工作台选人 + 调度候选池）都走这条
    过滤，因此用户在任何地方都选不到它们。要运维它们走按 id 的端点（重启、日志、
    引擎版本），管理员照常有权限。
    """
    from sqlalchemy import or_

    # Admin users see all instances
    # Note: This is a synchronous filter function, so we can't do async DB lookup here.
    # The admin check is handled at a higher level. Here we just apply the member + shared filter.
    member_subq = (
        select(InstanceMember.instance_id)
        .where(
            InstanceMember.user_id == user_id,
            not_deleted(InstanceMember),
        )
    )

    query = query.where(
        Instance.is_builtin_host.is_(False),
        or_(
            Instance.id.in_(member_subq),
            Instance.agent_visibility == "global",
        ),
    )
    return query


async def list_members(
    instance_id: str, db: AsyncSession
) -> list[dict]:
    result = await db.execute(
        select(InstanceMember, User)
        .join(User, InstanceMember.user_id == User.id)
        .where(
            InstanceMember.instance_id == instance_id,
            not_deleted(InstanceMember),
            not_deleted(User),
        )
        .order_by(InstanceMember.created_at.asc())
    )
    return [
        {
            "id": m.id,
            "instance_id": m.instance_id,
            "user_id": m.user_id,
            "role": m.role,
            "user_name": u.name,
            "user_email": u.email,
            "user_avatar_url": u.avatar_url,
            "created_at": m.created_at,
        }
        for m, u in result.all()
    ]


async def add_member(
    instance_id: str,
    user_id: str,
    role: str,
    db: AsyncSession,
) -> dict:
    if role not in ASSIGNABLE_INSTANCE_ROLES:
        raise BadRequestError(f"无效的角色: {role}", "errors.instance.invalid_role")

    instance = (await db.execute(
        select(Instance).where(Instance.id == instance_id, not_deleted(Instance))
    )).scalar_one_or_none()
    if not instance:
        raise NotFoundError("实例不存在", "errors.instance.not_found")

    target_user = (await db.execute(
        select(User).where(User.id == user_id, not_deleted(User))
    )).scalar_one_or_none()
    if not target_user:
        raise NotFoundError("用户不存在", "errors.instance.user_not_found")

    # Org membership check removed — all users can be added as instance members

    existing = (await db.execute(
        select(InstanceMember).where(
            InstanceMember.instance_id == instance_id,
            InstanceMember.user_id == user_id,
            not_deleted(InstanceMember),
        )
    )).scalar_one_or_none()
    if existing:
        raise ConflictError("该用户已是实例成员", "errors.instance.member_already_exists")

    member = InstanceMember(
        instance_id=instance_id,
        user_id=user_id,
        role=role,
    )
    db.add(member)
    await db.commit()
    await db.refresh(member)

    return {
        "id": member.id,
        "instance_id": member.instance_id,
        "user_id": member.user_id,
        "role": member.role,
        "user_name": target_user.name,
        "user_email": target_user.email,
        "user_avatar_url": target_user.avatar_url,
        "created_at": member.created_at,
    }


async def update_member(
    instance_id: str,
    member_id: str,
    role: str,
    db: AsyncSession,
) -> dict:
    if role not in ASSIGNABLE_INSTANCE_ROLES:
        raise BadRequestError(f"无效的角色: {role}", "errors.instance.invalid_role")

    member = (await db.execute(
        select(InstanceMember).where(
            InstanceMember.id == member_id,
            InstanceMember.instance_id == instance_id,
            not_deleted(InstanceMember),
        )
    )).scalar_one_or_none()
    if not member:
        raise NotFoundError("成员不存在", "errors.instance.member_not_found")

    member.role = role
    await db.commit()
    await db.refresh(member)

    user = (
        await db.execute(
            select(User).where(
                User.id == member.user_id,
                User.deleted_at.is_(None),
            )
        )
    ).scalar_one()
    return {
        "id": member.id,
        "instance_id": member.instance_id,
        "user_id": member.user_id,
        "role": member.role,
        "user_name": user.name,
        "user_email": user.email,
        "user_avatar_url": user.avatar_url,
        "created_at": member.created_at,
    }


async def remove_member(
    instance_id: str,
    member_id: str,
    current_user_id: str,
    db: AsyncSession,
) -> None:
    member = (await db.execute(
        select(InstanceMember).where(
            InstanceMember.id == member_id,
            InstanceMember.instance_id == instance_id,
            not_deleted(InstanceMember),
        )
    )).scalar_one_or_none()
    if not member:
        raise NotFoundError("成员不存在", "errors.instance.member_not_found")

    if member.user_id == current_user_id:
        raise BadRequestError("不能移除自己", "errors.instance.cannot_remove_self")

    member.soft_delete()
    await db.commit()


async def search_candidate_users(
    instance_id: str,
    query_str: str,
    db: AsyncSession,
) -> list[dict]:
    """Search users who are NOT already instance members (excluding Admin users)."""
    existing_member_ids = (
        select(InstanceMember.user_id)
        .where(
            InstanceMember.instance_id == instance_id,
            not_deleted(InstanceMember),
        )
    )
    # Search all users who are NOT already instance members
    stmt = (
        select(User)
        .where(
            not_deleted(User),
            User.id.notin_(existing_member_ids),
        )
    )

    if query_str and query_str.strip():
        pattern = f"%{query_str.strip()}%"
        from sqlalchemy import or_
        stmt = stmt.where(or_(User.name.ilike(pattern), User.email.ilike(pattern)))

    stmt = stmt.limit(20)
    result = await db.execute(stmt)
    return [
        {
            "user_id": u.id,
            "name": u.name,
            "email": u.email,
            "avatar_url": u.avatar_url,
        }
        for u in result.scalars().all()
    ]
