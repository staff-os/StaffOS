"""Project service — 项目（工作空间）生命周期与成员管理。

资源归属是单归属模型：instances / knowledge_bases / workbench_sessions /
task_cases 各自持有 project_id。跨项目共享由资源自身的可见位表达，过滤条件统一
收敛在 ``app.services.project_scope``。
"""

import logging

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, ForbiddenError, NotFoundError
from app.models.instance import Instance
from app.models.knowledge import KnowledgeBase
from app.models.project import Project
from app.models.project_decision import ProjectDecision
from app.models.project_deliverable import ProjectDeliverable
from app.models.project_member import ProjectMember
from app.models.task_case import TaskCase
from app.models.user import User
from app.models.workbench_session import WorkbenchSession

logger = logging.getLogger(__name__)

DEFAULT_PROJECT_TITLE = "默认"


# ── 默认项目 ──────────────────────────────────────────────


async def get_default_project(db: AsyncSession) -> Project | None:
    """返回默认项目，不存在返回 None。"""
    return await db.scalar(
        select(Project).where(
            Project.is_default.is_(True),
            Project.deleted_at.is_(None),
        )
    )


async def ensure_default_project(
    db: AsyncSession, creator_id: str | None = None,
) -> Project:
    """确保默认项目存在，幂等。

    默认项目对所有登录用户可见，不写 ProjectMember 记录 —— 没有隔离需求的用户
    对项目概念无感。created_by 优先取传入的创建者，否则取最早的管理员。
    """
    existing = await get_default_project(db)
    if existing is not None:
        return existing

    owner_id = creator_id
    if owner_id is None:
        owner_id = await db.scalar(
            select(User.id).where(
                User.role == "admin",
                User.deleted_at.is_(None),
            ).order_by(
                User.created_at.asc(),
            ).limit(1)
        )
    if owner_id is None:
        raise BadRequestError(
            "系统没有管理员，无法创建默认项目",
            "errors.project.org_has_no_member",
        )

    project = Project(
        title=DEFAULT_PROJECT_TITLE,
        description="",
        objective="",
        status="active",
        is_default=True,
        created_by=owner_id,
        owner_id=owner_id,
    )
    # savepoint：并发下另一个请求可能已插入（唯一索引只允许一条默认项目），
    # 冲突只回滚这一步，不影响调用方所处的事务。
    try:
        async with db.begin_nested():
            db.add(project)
            await db.flush()
    except IntegrityError:
        existing = await get_default_project(db)
        if existing is None:
            raise
        return existing
    logger.info("Default project created: %s", project.id)
    return project


# ── 内部工具 ──────────────────────────────────────────────


async def _get_project_or_404(
    db: AsyncSession, project_id: str,
) -> Project:
    """获取项目，不存在时抛 404。"""
    result = await db.execute(
        select(Project).where(
            Project.id == project_id,
            Project.deleted_at.is_(None),
        )
    )
    project = result.scalar_one_or_none()
    if project is None:
        raise NotFoundError("项目不存在", "errors.project.not_found")
    return project


async def _count_relations(db: AsyncSession, project_id: str) -> dict:
    """统计项目下的资源数量（单归属，直接按 project_id 计数）。"""

    async def _count(model, extra=None) -> int:
        query = select(func.count()).select_from(model).where(
            model.project_id == project_id,
            model.deleted_at.is_(None),
        )
        if extra is not None:
            query = query.where(extra)
        return await db.scalar(query) or 0

    return {
        "instance_count": await _count(Instance),
        "kb_count": await _count(KnowledgeBase),
        "session_count": await _count(WorkbenchSession),
        "case_count": await _count(TaskCase),
        "member_count": await _count(ProjectMember),
        "decision_count": await _count(ProjectDecision),
        "deliverable_count": await _count(ProjectDeliverable),
    }


async def _to_info(db: AsyncSession, project: Project) -> dict:
    """将 Project ORM 对象转为带统计的 dict。"""
    counts = await _count_relations(db, project.id)
    return {
        "id": project.id,
        "title": project.title,
        "description": project.description,
        "objective": project.objective,
        "status": project.status,
        "is_default": project.is_default,
        "created_by": project.created_by,
        "owner_id": project.owner_id,
        "workspace_id": project.workspace_id,
        "created_at": project.created_at,
        "updated_at": project.updated_at,
        **counts,
    }


# ── Project CRUD ─────────────────────────────────────────


async def list_projects(
    db: AsyncSession,
    user_id: str,
    is_org_admin: bool = False,
    status: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict], int]:
    """列出可见项目：管理员看全部，普通成员看默认项目 + 自己参与的项目。"""
    base_query = select(Project).where(
        Project.deleted_at.is_(None),
    )
    if not is_org_admin:
        base_query = base_query.where(
            or_(
                Project.is_default.is_(True),
                Project.created_by == user_id,
                Project.owner_id == user_id,
                Project.id.in_(
                    select(ProjectMember.project_id).where(
                        ProjectMember.user_id == user_id,
                        ProjectMember.deleted_at.is_(None),
                    )
                ),
            )
        )
    if status:
        base_query = base_query.where(Project.status == status)
    if keyword:
        base_query = base_query.where(
            Project.title.ilike(f"%{keyword}%")
        )
    # 默认项目恒排第一，其余按创建时间倒序
    base_query = base_query.order_by(
        Project.is_default.desc(), Project.created_at.desc(),
    )

    # count
    count_query = select(func.count()).select_from(base_query.subquery())
    total = await db.scalar(count_query) or 0

    # paginate
    items_query = base_query.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(items_query)
    projects = result.scalars().all()

    data = [await _to_info(db, p) for p in projects]
    return data, total


async def get_project(
    db: AsyncSession, project_id: str,
) -> dict:
    """获取项目详情。"""
    project = await _get_project_or_404(db, project_id)
    return await _to_info(db, project)


async def create_project(
    db: AsyncSession,
    user_id: str,
    title: str,
    description: str = "",
    objective: str = "",
    workspace_id: str | None = None,
    owner_id: str | None = None,
) -> dict:
    """创建项目（创建者成为 owner）。"""
    project = Project(
        title=title,
        description=description,
        objective=objective,
        status="active",
        created_by=user_id,
        owner_id=owner_id or user_id,
        workspace_id=workspace_id,
    )
    db.add(project)
    await db.flush()
    owner_member = ProjectMember(
        project_id=project.id,
        user_id=owner_id or user_id,
        role="owner",
    )
    db.add(owner_member)
    await db.flush()
    logger.info("Project created: %s (user=%s)", project.id, user_id)
    return await _to_info(db, project)


async def update_project(
    db: AsyncSession,
    project_id: str,
        **updates,
) -> dict:
    """更新项目字段。"""
    project = await _get_project_or_404(db, project_id)
    await _ensure_project_mutable(project)
    if project.is_default and updates.get("status") not in (None, "active"):
        # 归档默认项目会让全组织失去落脚点
        raise BadRequestError(
            "默认项目不能变更状态", "errors.project.default_status_immutable",
        )
    for key, value in updates.items():
        if value is not None:
            setattr(project, key, value)
    await db.flush()
    # updated_at 用 SQL 侧 onupdate=now()，flush 后该属性处于过期状态，
    # 直接读会触发同步惰性加载（异步下抛 MissingGreenlet），先显式刷新。
    await db.refresh(project)
    return await _to_info(db, project)


async def delete_project(
    db: AsyncSession, project_id: str,
) -> None:
    """软删除项目；名下资源迁回默认项目，避免出现无归属的孤儿资源。"""
    project = await _get_project_or_404(db, project_id)
    if project.is_default:
        raise BadRequestError(
            "默认项目不可删除", "errors.project.default_undeletable",
        )

    fallback = await ensure_default_project(db)
    for model in (Instance, KnowledgeBase, WorkbenchSession, TaskCase):
        await db.execute(
            update(model)
            .where(model.project_id == project_id)
            .values(project_id=fallback.id)
        )

    project.soft_delete()

    # 项目自身的附属记录随项目软删
    for model in (ProjectDecision, ProjectDeliverable, ProjectMember):
        result = await db.execute(
            select(model).where(
                model.project_id == project_id,
                model.deleted_at.is_(None),
            )
        )
        for item in result.scalars().all():
            item.soft_delete()

    logger.info(
        "Project soft-deleted: %s, resources moved to default %s",
        project_id, fallback.id,
    )


async def project_overview(
    db: AsyncSession, project_id: str,
) -> dict:
    """项目只读概览：基础信息 + 名下资源清单（供管理端查看）。"""
    project = await _get_project_or_404(db, project_id)
    info = await _to_info(db, project)

    instances = (await db.execute(
        select(Instance.id, Instance.name, Instance.agent_display_name)
        .where(
            Instance.project_id == project_id,
            Instance.deleted_at.is_(None),
        ).order_by(Instance.created_at.desc())
    )).all()
    kbs = (await db.execute(
        select(KnowledgeBase.id, KnowledgeBase.name, KnowledgeBase.visibility)
        .where(
            KnowledgeBase.project_id == project_id,
            KnowledgeBase.deleted_at.is_(None),
        ).order_by(KnowledgeBase.created_at.desc())
    )).all()

    info["instances"] = [
        {"id": i, "name": display or name} for i, name, display in instances
    ]
    info["knowledge_bases"] = [
        {"id": i, "name": name, "visibility": v} for i, name, v in kbs
    ]
    return info


# ── 项目角色与生命周期 ─────────────────────────────────────

PROJECT_WRITE_ROLES = ("owner", "admin", "member")
PROJECT_ADMIN_ROLES = ("owner", "admin")


async def _ensure_project_mutable(project: Project) -> None:
    """项目生命周期写操作校验：archived 全部拒绝。"""
    if project.status == "archived":
        raise BadRequestError("项目已归档，只读", "errors.project.archived")


# ── ProjectMember ─────────────────────────────────────────


async def list_project_members(
    db: AsyncSession, project_id: str,
) -> list[dict]:
    """列出项目成员。默认项目不维护成员表，返回空列表。"""
    project = await _get_project_or_404(db, project_id)
    if project.is_default:
        return []
    result = await db.execute(
        select(ProjectMember, User.name, User.email)
        .join(User, User.id == ProjectMember.user_id)
        .where(
            ProjectMember.project_id == project_id,
            ProjectMember.deleted_at.is_(None),
        ).order_by(ProjectMember.created_at.desc())
    )
    return [
        {
            "id": m.id,
            "project_id": m.project_id,
            "user_id": m.user_id,
            "user_name": name,
            "user_email": email,
            "role": m.role,
            "created_at": m.created_at,
        }
        for m, name, email in result.all()
    ]


def _ensure_not_default(project: Project) -> None:
    """No-op: default project concept removed with multi-tenant."""
    pass


async def add_project_member(
    db: AsyncSession,
    project_id: str,
    user_id: str,
    role: str = "member",
) -> dict:
    """添加项目成员（owner 由 owner_id/created_by 决定，不通过成员表授予）。"""
    project = await _get_project_or_404(db, project_id)
    _ensure_not_default(project)
    await _ensure_project_mutable(project)

    existing = await db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user_id,
            ProjectMember.deleted_at.is_(None),
        )
    )
    if existing is not None:
        return {
            "id": existing.id,
            "project_id": existing.project_id,
            "user_id": existing.user_id,
            "role": existing.role,
            "created_at": existing.created_at,
        }

    member = ProjectMember(
        project_id=project_id,
        user_id=user_id,
        role=role,
    )
    db.add(member)
    await db.flush()
    return {
        "id": member.id,
        "project_id": member.project_id,
        "user_id": member.user_id,
        "role": member.role,
        "created_at": member.created_at,
    }


async def update_project_member(
    db: AsyncSession,
    project_id: str,
    user_id: str,
    role: str,
) -> dict:
    """更新成员角色；owner 不可降级。"""
    project = await _get_project_or_404(db, project_id)
    _ensure_not_default(project)
    await _ensure_project_mutable(project)

    if project.owner_id == user_id or project.created_by == user_id:
        raise BadRequestError("项目负责人不可降级", "errors.project.owner_immutable")

    result = await db.execute(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user_id,
            ProjectMember.deleted_at.is_(None),
        )
    )
    member = result.scalar_one_or_none()
    if member is None:
        raise NotFoundError("成员不存在", "errors.project.member_not_found")
    member.role = role
    await db.flush()
    return {
        "id": member.id,
        "project_id": member.project_id,
        "user_id": member.user_id,
        "role": member.role,
        "created_at": member.created_at,
    }


async def remove_project_member(
    db: AsyncSession, project_id: str, user_id: str,
) -> None:
    """移除成员；owner 不可移除。"""
    project = await _get_project_or_404(db, project_id)
    _ensure_not_default(project)
    await _ensure_project_mutable(project)

    if project.owner_id == user_id or project.created_by == user_id:
        raise BadRequestError("项目负责人不可移除", "errors.project.owner_immutable")

    result = await db.execute(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user_id,
            ProjectMember.deleted_at.is_(None),
        )
    )
    member = result.scalar_one_or_none()
    if member is None:
        raise NotFoundError("成员不存在", "errors.project.member_not_found")
    member.soft_delete()


# ── 访问校验 ──────────────────────────────────────────────


async def is_project_accessible(
    db: AsyncSession, project: Project, user,
) -> bool:
    """用户能否访问该项目：管理员/默认项目/项目成员（含 owner 兜底）。"""
    if user.is_super_admin or user.role == "admin" or project.is_default:
        return True

    if project.owner_id == user.id or project.created_by == user.id:
        return True

    member = await db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == project.id,
            ProjectMember.user_id == user.id,
            ProjectMember.deleted_at.is_(None),
        )
    )
    return member is not None


async def resolve_scope_project(
    db: AsyncSession, user, requested_id: str | None,
) -> Project | None:
    """读路径的作用域解析：没传返回 None（不过滤），传了但不可访问抛 403。

    与 ``deps.get_project_scope`` 同口径，供不走 ``_get_current_user_dep``
    的入口（知识库 API 兼容 Agent Token）复用。
    """
    if not requested_id:
        return None
    project = await db.scalar(
        select(Project).where(
            Project.id == requested_id,
            Project.deleted_at.is_(None),
        )
    )
    if project is None or not await is_project_accessible(db, project, user):
        raise ForbiddenError("无权访问该项目", "errors.project.not_accessible")
    return project


async def resolve_project_id(
    db: AsyncSession, user, requested_id: str | None,
) -> str:
    """把请求侧传来的项目 id 收敛为一个可访问的项目 id。

    给创建资源的路径用（部署实例、建知识库）：请求没带或无权访问时一律回落到
    默认项目，保证新资源总有归属，不会出现无项目的孤儿。
    """
    if requested_id:
        project = await db.scalar(
            select(Project).where(
                Project.id == requested_id,
                Project.deleted_at.is_(None),
            )
        )
        if project is not None and await is_project_accessible(db, project, user):
            return project.id
    return (await ensure_default_project(db, user.id)).id


async def ensure_project_accessible(
    db: AsyncSession, project_id: str, user,
) -> Project:
    """读级项目访问校验；不可访问一律 404（避免项目枚举）。"""
    project = await _get_project_or_404(db, project_id)
    if not await is_project_accessible(db, project, user):
        raise NotFoundError("项目不存在", "errors.project.not_found")
    return project


# ── ProjectDecision ──────────────────────────────────────


async def list_project_decisions(
    db: AsyncSession, project_id: str,
) -> list[dict]:
    """列出项目决策记录。"""
    await _get_project_or_404(db, project_id)
    result = await db.execute(
        select(ProjectDecision).where(
            ProjectDecision.project_id == project_id,
            ProjectDecision.deleted_at.is_(None),
        ).order_by(ProjectDecision.created_at.desc())
    )
    return [
        {
            "id": d.id,
            "project_id": d.project_id,
            "content": d.content,
            "decided_by": d.decided_by,
            "decided_by_type": d.decided_by_type,
            "source_session_id": d.source_session_id,
            "source_message_id": d.source_message_id,
            "created_at": d.created_at,
        }
        for d in result.scalars().all()
    ]


async def add_project_decision(
    db: AsyncSession,
    project_id: str,
    content: str,
    decided_by: str,
    decided_by_type: str = "user",
    source_session_id: str | None = None,
    source_message_id: str | None = None,
) -> dict:
    """添加项目决策记录。"""
    project = await _get_project_or_404(db, project_id)
    await _ensure_project_mutable(project)
    decision = ProjectDecision(
        project_id=project_id,
        content=content,
        decided_by=decided_by,
        decided_by_type=decided_by_type,
        source_session_id=source_session_id,
        source_message_id=source_message_id,
    )
    db.add(decision)
    await db.flush()
    return {
        "id": decision.id,
        "project_id": decision.project_id,
        "content": decision.content,
        "decided_by": decision.decided_by,
        "decided_by_type": decision.decided_by_type,
        "source_session_id": decision.source_session_id,
        "source_message_id": decision.source_message_id,
        "created_at": decision.created_at,
    }


async def delete_project_decision(
    db: AsyncSession, decision_id: str,
) -> None:
    """软删除项目决策记录。"""
    result = await db.execute(
        select(ProjectDecision).where(
            ProjectDecision.id == decision_id,
            ProjectDecision.deleted_at.is_(None),
        )
    )
    decision = result.scalar_one_or_none()
    if decision is None:
        raise NotFoundError("决策记录不存在", "errors.project.decision_not_found")

    project = await db.scalar(
        select(Project).where(
            Project.id == decision.project_id,
            Project.deleted_at.is_(None),
        )
    )
    if project is None:
        raise NotFoundError("项目不存在", "errors.project.not_found")

    decision.soft_delete()


# ── ProjectDeliverable ───────────────────────────────────


async def list_project_deliverables(
    db: AsyncSession, project_id: str,
) -> list[dict]:
    """列出项目交付物。"""
    await _get_project_or_404(db, project_id)
    result = await db.execute(
        select(ProjectDeliverable).where(
            ProjectDeliverable.project_id == project_id,
            ProjectDeliverable.deleted_at.is_(None),
        ).order_by(ProjectDeliverable.created_at.desc())
    )
    return [
        {
            "id": d.id,
            "project_id": d.project_id,
            "name": d.name,
            "kind": d.kind,
            "storage_key": d.storage_key,
            "content": d.content,
            "url": d.url,
            "source_session_id": d.source_session_id,
            "created_at": d.created_at,
        }
        for d in result.scalars().all()
    ]


async def add_project_deliverable(
    db: AsyncSession,
    project_id: str,
    name: str,
    kind: str = "note",
    storage_key: str | None = None,
    content: str | None = None,
    url: str | None = None,
    source_session_id: str | None = None,
) -> dict:
    """添加项目交付物。"""
    project = await _get_project_or_404(db, project_id)
    await _ensure_project_mutable(project)
    deliverable = ProjectDeliverable(
        project_id=project_id,
        name=name,
        kind=kind,
        storage_key=storage_key,
        content=content,
        url=url,
        source_session_id=source_session_id,
    )
    db.add(deliverable)
    await db.flush()
    return {
        "id": deliverable.id,
        "project_id": deliverable.project_id,
        "name": deliverable.name,
        "kind": deliverable.kind,
        "storage_key": deliverable.storage_key,
        "content": deliverable.content,
        "url": deliverable.url,
        "source_session_id": deliverable.source_session_id,
        "created_at": deliverable.created_at,
    }


async def delete_project_deliverable(
    db: AsyncSession, deliverable_id: str,
) -> None:
    """软删除项目交付物。"""
    result = await db.execute(
        select(ProjectDeliverable).where(
            ProjectDeliverable.id == deliverable_id,
            ProjectDeliverable.deleted_at.is_(None),
        )
    )
    deliverable = result.scalar_one_or_none()
    if deliverable is None:
        raise NotFoundError("交付物不存在", "errors.project.deliverable_not_found")

    project = await db.scalar(
        select(Project).where(
            Project.id == deliverable.project_id,
            Project.deleted_at.is_(None),
        )
    )
    if project is None:
        raise NotFoundError("项目不存在", "errors.project.not_found")

    deliverable.soft_delete()
