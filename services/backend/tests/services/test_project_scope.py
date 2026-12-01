"""项目作用域（单归属 + 全站共享位）的服务级测试。

覆盖：默认项目自动创建与幂等、共享位跨项目可见、会话可见性两套规则、
删除项目时资源迁回默认项目。
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenError, NotFoundError
from app.models.cluster import Cluster
from app.models.instance import Instance
from app.models.instance_member import InstanceMember
from app.models.knowledge import KnowledgeBase
from app.models.project import Project
from app.models.project_member import ProjectMember
from app.models.user import User
from app.models.workbench_session import WorkbenchSession
from app.services import project_service, workbench_service


async def _mk_project(
    db: AsyncSession, user: User, title: str = "p",
) -> Project:
    project = Project(
        title=title, description="", objective="",
        status="active", created_by=user.id, owner_id=user.id,
    )
    db.add(project)
    await db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=user.id, role="owner"))
    await db.commit()
    await db.refresh(project)
    return project


async def _mk_user(db: AsyncSession, name: str, role: str = "user") -> User:
    user = User(
        name=f"{name}-{uuid.uuid4().hex[:6]}",
        email=f"{name}-{uuid.uuid4().hex[:8]}@example.com",
        role=role,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


async def _mk_instance(
    db: AsyncSession, user: User, cluster: Cluster,
    *, project_id: str | None = None, visibility: str = "private",
) -> Instance:
    inst = Instance(
        name=f"i-{uuid.uuid4().hex[:6]}", slug=f"i-{uuid.uuid4().hex[:8]}",
        cluster_id=cluster.id, namespace="ns", image_version="v1",
        created_by=user.id,
        project_id=project_id, agent_visibility=visibility,
    )
    db.add(inst)
    await db.flush()
    db.add(InstanceMember(instance_id=inst.id, user_id=user.id, role="admin"))
    await db.commit()
    await db.refresh(inst)
    return inst


# ── 默认项目 ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ensure_default_project_idempotent(
    db_session, test_user_fixture,
):

    first = await project_service.ensure_default_project(db_session, test_user_fixture.id)
    await db_session.commit()
    assert first.is_default is True
    assert first.title == project_service.DEFAULT_PROJECT_TITLE
    assert first.created_by == test_user_fixture.id

    second = await project_service.ensure_default_project(db_session, test_user_fixture.id)
    assert second.id == first.id


@pytest.mark.asyncio
async def test_default_project_accessible_to_every_member(
    db_session, test_user_fixture,
):
    """默认项目不写 ProjectMember，但所有登录用户都能访问。"""
    default = await project_service.ensure_default_project(db_session, test_user_fixture.id)
    await db_session.commit()

    plain = await _mk_user(db_session, "plain")
    assert await project_service.is_project_accessible(db_session, default, plain) is True

    # 显式项目对非成员关闭
    private = await _mk_project(db_session, test_user_fixture, "private")
    assert await project_service.is_project_accessible(db_session, private, plain) is False
    with pytest.raises(ForbiddenError):
        await project_service.resolve_scope_project(
            db_session, plain, private.id,
        )


@pytest.mark.asyncio
async def test_resolve_project_id_falls_back_to_default(
    db_session, test_user_fixture,
):

    # 没传 / 传了不可访问的 id，都回落默认项目，保证新资源不成孤儿
    pid = await project_service.resolve_project_id(
        db_session, test_user_fixture, None,
    )
    await db_session.commit()
    default = await project_service.get_default_project(db_session)
    assert pid == default.id

    pid = await project_service.resolve_project_id(
        db_session, test_user_fixture, "not-a-real-project",
    )
    assert pid == default.id


# ── 资源可见性 ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_globally_shared_instance_visible_across_projects(
    db_session, test_user_fixture, test_cluster_fixture,
):
    p1 = await _mk_project(db_session, test_user_fixture, "p1")
    p2 = await _mk_project(db_session, test_user_fixture, "p2")

    own = await _mk_instance(
        db_session, test_user_fixture, test_cluster_fixture,
        project_id=p1.id,
    )
    shared = await _mk_instance(
        db_session, test_user_fixture, test_cluster_fixture,
        project_id=p2.id, visibility="global",
    )

    ids = [
        i["id"] for i in await workbench_service.list_bindable_instances(
            db_session, test_user_fixture.id, project=p1,
        )
    ]
    # p1 私有实例在，p2 的实例靠 agent_visibility='global'（全站共享）也在
    assert own.id in ids
    assert shared.id in ids

    other = await _mk_instance(
        db_session, test_user_fixture, test_cluster_fixture,
        project_id=p2.id,
    )
    ids = [
        i["id"] for i in await workbench_service.list_bindable_instances(
            db_session, test_user_fixture.id, project=p1,
        )
    ]
    assert other.id not in ids


@pytest.mark.asyncio
async def test_global_kb_visible_across_projects(
    db_session, test_user_fixture,
):
    from app.services.knowledge import kb_service

    p1 = await _mk_project(db_session, test_user_fixture, "p1")
    p2 = await _mk_project(db_session, test_user_fixture, "p2")

    own = KnowledgeBase(
        name="own", created_by=test_user_fixture.id,
        visibility="private", project_id=p1.id,
    )
    shared = KnowledgeBase(
        name="shared", created_by=test_user_fixture.id,
        visibility="global", project_id=p2.id,
    )
    other = KnowledgeBase(
        name="other", created_by=test_user_fixture.id,
        visibility="private", project_id=p2.id,
    )
    db_session.add_all([own, shared, other])
    await db_session.commit()

    ids = {
        kb.id for kb in await kb_service.list_kbs(
            db_session, test_user_fixture, project=p1,
        )
    }
    assert own.id in ids
    assert shared.id in ids
    assert other.id not in ids


# ── 会话可见性 ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_session_visibility_default_vs_explicit_project(
    db_session, test_user_fixture, test_workspace_fixture,
):
    """默认项目内会话仅创建者可见；显式项目内会话对项目成员可见。"""
    default = await project_service.ensure_default_project(db_session, test_user_fixture.id)
    await db_session.commit()

    member = await _mk_user(db_session, "member")
    project = await _mk_project(db_session, test_user_fixture, "p")
    await project_service.add_project_member(
        db_session, project.id, member.id, "member",
    )
    await db_session.commit()

    in_default = await workbench_service.create_workbench_session(
        db_session, test_workspace_fixture.id, test_user_fixture.id,
        title="default-scoped", project_id=default.id,
    )
    in_project = await workbench_service.create_workbench_session(
        db_session, test_workspace_fixture.id, test_user_fixture.id,
        title="project-scoped", project_id=project.id,
    )

    # 默认项目作用域下，member 看不到别人的会话
    visible, _ = await workbench_service.list_workbench_sessions(
        db_session, member.id, project=default,
    )
    assert in_default.id not in [s.id for s in visible]

    # 显式项目作用域下，member 能看到项目内会话
    visible, _ = await workbench_service.list_workbench_sessions(
        db_session, member.id, project=project,
    )
    assert in_project.id in [s.id for s in visible]

    # 逐条访问校验同口径
    await workbench_service.ensure_session_accessible(db_session, member, in_project)
    with pytest.raises(NotFoundError):
        await workbench_service.ensure_session_accessible(db_session, member, in_default)


@pytest.mark.asyncio
async def test_kb_scope_clause_filters_inherited_config(
    db_session, test_user_fixture,
):
    """建会话时用它裁剪实例已装配的知识库，防止跨项目泄漏。"""
    from app.services.project_scope import kb_scope_clause

    p1 = await _mk_project(db_session, test_user_fixture, "p1")
    p2 = await _mk_project(db_session, test_user_fixture, "p2")

    in_scope = KnowledgeBase(
        name="in", created_by=test_user_fixture.id,
        visibility="private", project_id=p1.id,
    )
    shared = KnowledgeBase(
        name="shared", created_by=test_user_fixture.id,
        visibility="global", project_id=p2.id,
    )
    out_scope = KnowledgeBase(
        name="out", created_by=test_user_fixture.id,
        visibility="private", project_id=p2.id,
    )
    db_session.add_all([in_scope, shared, out_scope])
    await db_session.commit()

    inherited = [in_scope.id, shared.id, out_scope.id]
    rows = await db_session.execute(
        select(KnowledgeBase.id).where(
            KnowledgeBase.id.in_(inherited),
            KnowledgeBase.deleted_at.is_(None),
            kb_scope_clause(p1),
        )
    )
    assert set(rows.scalars().all()) == {in_scope.id, shared.id}


# ── 删除项目 ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_delete_project_migrates_resources_to_default(
    db_session, test_user_fixture, test_workspace_fixture,
    test_cluster_fixture,
):
    default = await project_service.ensure_default_project(db_session, test_user_fixture.id)
    await db_session.commit()

    project = await _mk_project(db_session, test_user_fixture, "doomed")
    inst = await _mk_instance(
        db_session, test_user_fixture, test_cluster_fixture,
        project_id=project.id,
    )
    kb = KnowledgeBase(
        name="kb", created_by=test_user_fixture.id,
        visibility="private", project_id=project.id,
    )
    db_session.add(kb)
    await db_session.commit()
    session = await workbench_service.create_workbench_session(
        db_session, test_workspace_fixture.id, test_user_fixture.id,
        title="s", project_id=project.id,
    )

    await project_service.delete_project(db_session, project.id)
    await db_session.commit()

    for model, obj_id in ((Instance, inst.id), (KnowledgeBase, kb.id),
                          (WorkbenchSession, session.id)):
        moved = await db_session.scalar(select(model).where(model.id == obj_id))
        await db_session.refresh(moved)
        assert moved.project_id == default.id


@pytest.mark.asyncio
async def test_default_project_cannot_be_deleted(
    db_session, test_user_fixture,
):
    default = await project_service.ensure_default_project(db_session, test_user_fixture.id)
    await db_session.commit()

    with pytest.raises(Exception) as exc:
        await project_service.delete_project(db_session, default.id)
    assert getattr(exc.value, "message_key", None) == "errors.project.default_undeletable"
