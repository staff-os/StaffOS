"""FastAPI dependency injection – DB session + RBAC helpers."""

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# 引擎与会话工厂现居 app.core.db（见该模块文件头：拆分是为了断开与 security 的
# 循环导入）。这里原样 re-export，既有的 ``from app.core.deps import get_db`` /
# ``async_session_factory`` / ``engine`` 无需改动。
from app.core.db import async_session_factory, engine, get_db  # noqa: F401

# ── RBAC Dependencies ────────────────────────────────────

def _get_current_user_dep():
    """取 security.get_current_user。

    注意这不是「延迟导入」：调用点写作 ``Depends(_get_current_user_dep())``，
    函数默认值在模块加载时就求值了，所以这里等价于模块级 ``import security``。
    以前靠它规避循环导入其实没生效，真正的修复是把 get_db 拆去 app.core.db。
    """
    from app.core.security import get_current_user
    return get_current_user


def _get_current_user_or_agent_dep():
    """取 security.get_current_user_or_agent，说明同 _get_current_user_dep。"""
    from app.core.security import get_current_user_or_agent
    return get_current_user_or_agent


async def require_admin(
    user=Depends(_get_current_user_dep()),
):
    """要求当前用户是管理员（admin 角色或超管），返回 user。"""
    if not (user.role == "admin" or user.is_super_admin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error_code": 40311,
                "message_key": "errors.auth.admin_required",
                "message": "仅限管理员操作",
            },
        )
    return user


async def require_super_admin_dep(
    user=Depends(_get_current_user_dep()),
):
    """仅平台超管可访问，返回 user。"""
    if not user.is_super_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error_code": 40310,
                "message_key": "errors.auth.super_admin_required",
                "message": "仅限平台管理员操作",
            },
        )
    return user


# ── Project 资源隔离（项目级 RBAC） ────────────────────────


async def get_project_scope(
    request: Request,
    db: AsyncSession = Depends(get_db),
    user=Depends(_get_current_user_dep()),
):
    """解析请求头 ``X-Project-Id``，返回 ProjectScope(user, project)。

    不带头的请求（portal、管理端全量视图）``project`` 为 None，不做项目过滤；
    带头但不可访问时返回 403，前端据此回落。
    """
    from app.models.project import Project
    from app.services import project_service
    from app.services.project_scope import ProjectScope

    project_id = (request.headers.get("X-Project-Id") or "").strip()
    if not project_id:
        return ProjectScope(user=user, project=None)

    project = await db.scalar(
        select(Project).where(
            Project.id == project_id,
            Project.deleted_at.is_(None),
        )
    )
    if project is None or not await project_service.is_project_accessible(
        db, project, user,
    ):
        raise HTTPException(
            status_code=403,
            detail={
                "error_code": 40341,
                "message_key": "errors.project.not_accessible",
                "message": "无权访问该项目",
            },
        )
    return ProjectScope(user=user, project=project)


async def get_current_project(
    request: Request,
    db: AsyncSession = Depends(get_db),
    user=Depends(_get_current_user_dep()),
):
    """解析路径 project_id，返回 (user, project, role)。

    超管直通（role=owner）；项目成员返回成员角色；
    其余一律 404（避免项目枚举）。
    """
    from app.models.project import Project
    from app.models.project_member import ProjectMember

    project_id = request.path_params.get("project_id")
    if not project_id:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": 40040,
                "message_key": "errors.project.id_required",
                "message": "缺少项目 ID",
            },
        )

    result = await db.execute(
        select(Project).where(
            Project.id == project_id,
            Project.deleted_at.is_(None),
        )
    )
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": 40440,
                "message_key": "errors.project.not_found",
                "message": "项目不存在",
            },
        )

    if user.is_super_admin:
        return user, project, "owner"

    if user.role == "admin":
        return user, project, "admin"

    result = await db.execute(
        select(ProjectMember).where(
            ProjectMember.project_id == project.id,
            ProjectMember.user_id == user.id,
            ProjectMember.deleted_at.is_(None),
        )
    )
    member = result.scalar_one_or_none()
    if member is not None:
        role = member.role
    elif project.owner_id == user.id or project.created_by == user.id:
        role = "owner"
    else:
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": 40440,
                "message_key": "errors.project.not_found",
                "message": "项目不存在",
            },
        )
    return user, project, role


async def require_project_admin(
    request: Request,
    db: AsyncSession = Depends(get_db),
    user=Depends(_get_current_user_dep()),
):
    """要求当前用户能管理该项目，返回 (user, project)。

    admin 角色对全部项目具备管理权限；
    项目自身的 owner/admin 同样放行。
    """
    from app.models.project import Project
    from app.models.project_member import ProjectMember

    project_id = request.path_params.get("project_id")
    result = await db.execute(
        select(Project).where(
            Project.id == project_id,
            Project.deleted_at.is_(None),
        )
    )
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": 40440,
                "message_key": "errors.project.not_found",
                "message": "项目不存在",
            },
        )

    if user.is_super_admin or user.role == "admin":
        return user, project

    result = await db.execute(
        select(ProjectMember).where(
            ProjectMember.project_id == project.id,
            ProjectMember.user_id == user.id,
            ProjectMember.deleted_at.is_(None),
        )
    )
    member = result.scalar_one_or_none()
    role = member.role if member is not None else None
    if project.owner_id == user.id or project.created_by == user.id:
        role = "owner"
    if role not in ("owner", "admin"):
        raise HTTPException(
            status_code=403,
            detail={
                "error_code": 40340,
                "message_key": "errors.project.admin_required",
                "message": "仅项目管理员可执行此操作",
            },
        )
    return user, project
