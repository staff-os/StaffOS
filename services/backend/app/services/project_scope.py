"""项目作用域 —— 资源可见性过滤条件的唯一来源。

单归属模型下，每个资源持有 project_id；跨项目共享复用资源自身的可见位
（实例 ``agent_visibility='global'``、知识库 ``visibility='global'``），让
全局共享的 AI 员工与公共知识库在所有项目里都能用。

作用域来自请求头 ``X-Project-Id``：不带头的请求（portal、管理端全量视图）
``project`` 为 None，不做项目过滤。
"""

from dataclasses import dataclass

from sqlalchemy import and_, or_

from app.models.instance import Instance
from app.models.knowledge import KbVisibility, KnowledgeBase
from app.models.project import Project
from app.models.task_case import TaskCase
from app.models.workbench_session import WorkbenchSession


@dataclass(frozen=True)
class ProjectScope:
    """当前请求的项目作用域。``project`` 为 None 表示不做项目过滤。"""

    user: object
    project: Project | None

    @property
    def project_id(self) -> str | None:
        return self.project.id if self.project else None


def instance_scope_clause(project: Project):
    """实例可见条件：属于该项目，或全局共享。"""
    return or_(
        Instance.project_id == project.id,
        Instance.agent_visibility == "global",
    )


def kb_scope_clause(project: Project):
    """知识库可见条件：属于该项目，或全局公开。"""
    return or_(
        KnowledgeBase.project_id == project.id,
        KnowledgeBase.visibility == KbVisibility.global_.value,
    )


def session_scope_clause(project: Project, user_id: str):
    """会话可见条件：属于该项目，或未归属任何项目（项目作用域引入前创建的）；
    默认项目下再收敛到自己创建的。

    默认项目对所有登录用户开放且不写成员表，若只按 project_id 过滤，等于把每个人
    在默认项目里的私聊摊给全站。与 ``workbench_service.ensure_session_accessible``
    同口径 —— 那边逐条访问时已经这么判了，列表这边此前漏了。
    """
    clause = or_(
        WorkbenchSession.project_id == project.id,
        WorkbenchSession.project_id.is_(None),
    )
    if project.is_default:
        return and_(clause, WorkbenchSession.user_id == user_id)
    return clause


def case_scope_clause(project: Project):
    """案例可见条件：属于该项目。"""
    return TaskCase.project_id == project.id
