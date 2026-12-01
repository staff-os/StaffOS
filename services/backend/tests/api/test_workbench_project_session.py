"""项目作用域下的工作台接口：X-Project-Id 过滤与会话归属。"""

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_current_user
from app.main import app
from app.models.project import Project
from app.models.project_member import ProjectMember
from app.models.user import User
from app.services import project_service, workbench_service

API = "/api/v1"


def _client_for(user: User) -> AsyncClient:
    app.dependency_overrides[get_current_user] = lambda: user
    transport = ASGITransport(app=app)
    return AsyncClient(transport=transport, base_url="http://test")


async def _mk_project(db: AsyncSession, user: User, title: str = "p") -> Project:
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


async def _mk_user(db: AsyncSession, name: str = "u", role: str = "user") -> User:
    user = User(
        name=f"{name}-{uuid.uuid4().hex[:6]}",
        email=f"{name}-{uuid.uuid4().hex[:8]}@example.com",
        role=role,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


@pytest.mark.asyncio
async def test_sessions_filtered_by_project_header(
    db_session, test_user_fixture, test_workspace_fixture,
):
    """带 X-Project-Id 只看该项目的会话，不带则维持「只看自己的」。"""
    p1 = await _mk_project(db_session, test_user_fixture, "p1")
    p2 = await _mk_project(db_session, test_user_fixture, "p2")

    s1 = await workbench_service.create_workbench_session(
        db_session, test_workspace_fixture.id, test_user_fixture.id,
        title="in-p1", project_id=p1.id,
    )
    s2 = await workbench_service.create_workbench_session(
        db_session, test_workspace_fixture.id, test_user_fixture.id,
        title="in-p2", project_id=p2.id,
    )

    async with _client_for(test_user_fixture) as c:
        r = await c.get(f"{API}/workbench/sessions", headers={"X-Project-Id": p1.id})
        assert r.status_code == 200, r.text
        ids = [s["id"] for s in r.json()["data"]["sessions"]]
        assert s1.id in ids
        assert s2.id not in ids

        # 不带头：不按项目收敛，本人的全部会话都在
        r = await c.get(f"{API}/workbench/sessions")
        ids = [s["id"] for s in r.json()["data"]["sessions"]]
        assert s1.id in ids and s2.id in ids


@pytest.mark.asyncio
async def test_create_session_inherits_scope_project(
    db_session, test_user_fixture, test_workspace_fixture, test_cluster_fixture,
):
    """会话归属由请求头决定，不再由请求体传项目。"""
    project = await _mk_project(db_session, test_user_fixture)

    async with _client_for(test_user_fixture) as c:
        r = await c.post(
            f"{API}/workbench/sessions",
            json={"title": "s"},
            headers={"X-Project-Id": project.id},
        )
        assert r.status_code == 200, r.text
        assert r.json()["data"]["project_id"] == project.id


@pytest.mark.asyncio
async def test_inaccessible_project_header_rejected(db_session, test_user_fixture):
    """作用域指向无权访问的项目时 403，前端据此回落默认项目。"""
    project = await _mk_project(db_session, test_user_fixture)
    outsider = await _mk_user(db_session, "outsider")

    async with _client_for(outsider) as c:
        r = await c.get(f"{API}/workbench/sessions", headers={"X-Project-Id": project.id})
        assert r.status_code == 403
        assert r.json()["message_key"] == "errors.project.not_accessible"


@pytest.mark.asyncio
async def test_default_project_sessions_stay_private(
    db_session, test_user_fixture, test_workspace_fixture,
):
    """默认项目对所有登录用户可见，但里面的会话仍只有创建者能看到。"""
    default = await project_service.ensure_default_project(
        db_session, test_user_fixture.id,
    )
    await db_session.commit()

    other = await _mk_user(db_session, "other")
    mine = await workbench_service.create_workbench_session(
        db_session, test_workspace_fixture.id, test_user_fixture.id,
        title="mine", project_id=default.id,
    )

    async with _client_for(other) as c:
        r = await c.get(f"{API}/workbench/sessions", headers={"X-Project-Id": default.id})
        assert r.status_code == 200, r.text
        assert mine.id not in [s["id"] for s in r.json()["data"]["sessions"]]

        r = await c.get(f"{API}/workbench/sessions/{mine.id}")
        assert r.status_code == 404
