"""KB 可见性 + 权限解析。

读权限：
- private:    仅创建者
- workspaces: 任意关联办公室的成员（含管理员直通）
- global:     任意登录用户

写权限（编辑 KB / 上传/删除文档 / 修改可见性）：
- private:    创建者 + 管理员
- workspaces: 创建者 + 关联办公室中持有 manage_knowledge 的成员 + 管理员
- global:     创建者 + 管理员

AI员工（actor_type='agent'）例外：proxy_token 会被解析成 instance.created_by 这个
用户身份，若沿用上述用户可见性，AI员工就能读到 owner 的全部知识库。因此 agent 身份
一律只按「显式关联」裁决——未关联即不可读、不可写；已关联的写操作再走 owner 的写权限。
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenError, NotFoundError
from app.models.base import not_deleted
from app.models.knowledge import KnowledgeBase, KnowledgeBaseWorkspace
from app.models.user import User
from app.models.workspace_member import WorkspaceMember


async def _is_admin(user: User) -> bool:
    """当前用户是否为平台管理员。"""
    return user.role == "admin" or user.is_super_admin


async def _load_kb(db: AsyncSession, kb_id: str) -> KnowledgeBase:
    result = await db.execute(
        select(KnowledgeBase).where(
            KnowledgeBase.id == kb_id,
            not_deleted(KnowledgeBase),
        )
    )
    kb = result.scalar_one_or_none()
    if kb is None:
        raise NotFoundError("知识库不存在", "errors.knowledge.kb_not_found")
    return kb


async def _kb_workspace_ids(db: AsyncSession, kb_id: str) -> list[str]:
    result = await db.execute(
        select(KnowledgeBaseWorkspace.workspace_id).where(
            KnowledgeBaseWorkspace.kb_id == kb_id,
            not_deleted(KnowledgeBaseWorkspace),
        )
    )
    return [row[0] for row in result.all()]


async def _kb_agent_instance_ids(db: AsyncSession, kb_id: str) -> list[str]:
    """返回与 KB 显式关联（未删除）的 AI员工 instance_id 列表。"""
    from app.models.knowledge import KnowledgeBaseAgent

    result = await db.execute(
        select(KnowledgeBaseAgent.instance_id).where(
            KnowledgeBaseAgent.kb_id == kb_id,
            not_deleted(KnowledgeBaseAgent),
        )
    )
    return [row[0] for row in result.all()]


def _agent_actor_id() -> str | None:
    """当前调用方为 AI员工 时返回其 instance_id，否则 None。

    基于 ambient auth actor（contextvar），与传入的 user 参数无关：agent 的请求会被
    解析成 instance.created_by 这个用户，靠 user 无法区分人和 AI员工。
    """
    from app.core.security import get_auth_actor

    actor = get_auth_actor()
    if actor is not None and actor.actor_type == "agent":
        return actor.actor_id
    return None


async def _agent_linked_kb_ids(
    db: AsyncSession, instance_id: str,
) -> list[str]:
    """返回该 AI员工显式关联（未删除）的 kb_id 列表。"""
    from app.models.knowledge import KnowledgeBaseAgent

    result = await db.execute(
        select(KnowledgeBaseAgent.kb_id).join(
            KnowledgeBase, KnowledgeBase.id == KnowledgeBaseAgent.kb_id,
        ).where(
            KnowledgeBaseAgent.instance_id == instance_id,
            not_deleted(KnowledgeBaseAgent),
            not_deleted(KnowledgeBase),
        )
    )
    return [row[0] for row in result.all()]


async def _user_workspace_perms(
    db: AsyncSession, user_id: str, workspace_ids: list[str],
) -> dict[str, list[str]]:
    """Return {workspace_id: permissions[]} for user across given workspaces."""
    if not workspace_ids:
        return {}
    result = await db.execute(
        select(
            WorkspaceMember.workspace_id,
            WorkspaceMember.permissions,
            WorkspaceMember.is_admin,
        ).where(
            WorkspaceMember.user_id == user_id,
            WorkspaceMember.workspace_id.in_(workspace_ids),
            not_deleted(WorkspaceMember),
        )
    )
    out: dict[str, list[str]] = {}
    for ws_id, perms, is_admin in result.all():
        # is_admin 直通所有权限
        if is_admin:
            out[ws_id] = ["*"]
        else:
            out[ws_id] = list(perms or [])
    return out


async def can_read_kb(
    db: AsyncSession, kb: KnowledgeBase, user: User,
) -> bool:
    """KB 可见性裁决（读）。"""
    # AI员工：只认显式关联，不继承 owner 的可见性
    agent_id = _agent_actor_id()
    if agent_id is not None:
        return agent_id in await _kb_agent_instance_ids(db, kb.id)

    # 管理员直通
    if await _is_admin(user):
        return True
    # 创建者直通
    if kb.created_by == user.id:
        return True

    if kb.visibility == "private":
        return False
    if kb.visibility == "global":
        # 单租户下没有组织边界，global 即对所有登录用户开放
        return True
    # workspaces：用户必须是任一关联办公室的成员
    ws_ids = await _kb_workspace_ids(db, kb.id)
    if not ws_ids:
        return False
    result = await db.execute(
        select(WorkspaceMember.id).where(
            WorkspaceMember.user_id == user.id,
            WorkspaceMember.workspace_id.in_(ws_ids),
            not_deleted(WorkspaceMember),
        ).limit(1)
    )
    return result.scalar_one_or_none() is not None


async def can_write_kb(
    db: AsyncSession, kb: KnowledgeBase, user: User,
) -> bool:
    """KB 写权限裁决（编辑/上传/删除）。"""
    # AI员工：未关联的 KB 一律不可写；已关联的再按 owner 的写权限裁决
    agent_id = _agent_actor_id()
    if agent_id is not None:
        if agent_id not in await _kb_agent_instance_ids(db, kb.id):
            return False

    if await _is_admin(user):
        return True
    if kb.created_by == user.id:
        return True
    if kb.visibility != "workspaces":
        return False
    # workspaces：需要任一关联办公室的 manage_knowledge 权限
    ws_ids = await _kb_workspace_ids(db, kb.id)
    perms = await _user_workspace_perms(db, user.id, ws_ids)
    for plist in perms.values():
        if "*" in plist or "manage_knowledge" in plist:
            return True
    return False


async def require_read(db: AsyncSession, kb_id: str, user: User) -> KnowledgeBase:
    kb = await _load_kb(db, kb_id)
    if not await can_read_kb(db, kb, user):
        raise ForbiddenError("无权访问该知识库", "errors.knowledge.read_denied")
    return kb


async def require_write(db: AsyncSession, kb_id: str, user: User) -> KnowledgeBase:
    kb = await _load_kb(db, kb_id)
    if not await can_write_kb(db, kb, user):
        raise ForbiddenError("无权修改该知识库", "errors.knowledge.write_denied")
    return kb


async def list_visible_kb_ids(
    db: AsyncSession, user: User,
) -> list[str] | None:
    """返回用户可见的 KB id 集合。

    返回 None 表示 "全部可见"（管理员），调用方可省略 IN 过滤。
    """
    # AI员工：只返回显式关联的 KB。必须在管理员直通之前判断，否则 owner 是管理员时
    # 会返回 None（全部可见），关联关系就被绕过了。
    agent_id = _agent_actor_id()
    if agent_id is not None:
        return await _agent_linked_kb_ids(db, agent_id)

    if await _is_admin(user):
        return None

    # 自己创建的 KB（任何 visibility 都可见）
    own = await db.execute(
        select(KnowledgeBase.id).where(
            KnowledgeBase.created_by == user.id,
            not_deleted(KnowledgeBase),
        )
    )
    visible: set[str] = {row[0] for row in own.all()}

    # 登录用户可见所有 global
    global_ = await db.execute(
        select(KnowledgeBase.id).where(
            KnowledgeBase.visibility == "global",
            not_deleted(KnowledgeBase),
        )
    )
    visible.update(row[0] for row in global_.all())

    # workspaces：通过用户所在工作区反查
    member_ws = await db.execute(
        select(WorkspaceMember.workspace_id).where(
            WorkspaceMember.user_id == user.id,
            not_deleted(WorkspaceMember),
        )
    )
    ws_ids = [row[0] for row in member_ws.all()]
    if ws_ids:
        kb_ids = await db.execute(
            select(KnowledgeBaseWorkspace.kb_id).join(
                KnowledgeBase, KnowledgeBase.id == KnowledgeBaseWorkspace.kb_id,
            ).where(
                KnowledgeBase.visibility == "workspaces",
                KnowledgeBaseWorkspace.workspace_id.in_(ws_ids),
                not_deleted(KnowledgeBaseWorkspace),
                not_deleted(KnowledgeBase),
            )
        )
        visible.update(row[0] for row in kb_ids.all())

    return list(visible)
