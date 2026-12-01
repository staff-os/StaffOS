"""项目资源隔离：角色矩阵与越权矩阵测试。

覆盖 viewer / member / admin / owner / 平台管理员 / 超管 六种身份 × 读写操作。
"""

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_current_user
from app.main import app
from app.models.user import User

API = "/api/v1"


def _client_for(user: User) -> AsyncClient:
    app.dependency_overrides[get_current_user] = lambda: user
    transport = ASGITransport(app=app)
    return AsyncClient(transport=transport, base_url="http://test")


async def _mk_user(
    db: AsyncSession, role: str = "user", name: str = "u",
) -> User:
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
async def test_project_role_matrix(db_session, test_user_fixture):
    owner = test_user_fixture
    member = await _mk_user(db_session, "user", "member")
    viewer = await _mk_user(db_session, "user", "viewer")
    outsider = await _mk_user(db_session, "user", "outsider")
    platform_admin = await _mk_user(db_session, "admin", "admin")

    async with _client_for(owner) as c:
        r = await c.post(f"{API}/projects", json={"title": "t", "objective": "o"})
        assert r.status_code == 200, r.text
        project_id = r.json()["data"]["id"]

    async with _client_for(owner) as c:
        r = await c.post(f"{API}/projects/{project_id}/members",
                         json={"user_id": member.id, "role": "member"})
        assert r.status_code == 200, r.text
        r = await c.post(f"{API}/projects/{project_id}/members",
                         json={"user_id": viewer.id, "role": "viewer"})
        assert r.status_code == 200, r.text

    # 读：owner / member / viewer / 平台管理员 200；非项目成员 404
    for user in (owner, member, viewer, platform_admin):
        async with _client_for(user) as c:
            r = await c.get(f"{API}/projects/{project_id}")
            assert r.status_code == 200, (user.name, r.text)
    async with _client_for(outsider) as c:
        r = await c.get(f"{API}/projects/{project_id}")
        assert r.status_code == 404

    # 写（决策）：member 200、viewer 403、非成员 404
    async with _client_for(member) as c:
        r = await c.post(f"{API}/projects/{project_id}/decisions",
                         json={"content": "d", "decided_by": member.id})
        assert r.status_code == 200, r.text
    async with _client_for(viewer) as c:
        r = await c.post(f"{API}/projects/{project_id}/decisions",
                         json={"content": "x", "decided_by": viewer.id})
        assert r.status_code == 403
    async with _client_for(outsider) as c:
        r = await c.post(f"{API}/projects/{project_id}/decisions",
                         json={"content": "x", "decided_by": outsider.id})
        assert r.status_code == 404

    # 成员管理：member 403、owner 200
    async with _client_for(member) as c:
        r = await c.post(f"{API}/projects/{project_id}/members",
                         json={"user_id": outsider.id, "role": "viewer"})
        assert r.status_code == 403
    async with _client_for(owner) as c:
        r = await c.post(f"{API}/projects/{project_id}/members",
                         json={"user_id": outsider.id, "role": "viewer"})
        assert r.status_code == 200, r.text

    # 项目 PATCH：owner 与平台管理员都可写 —— 项目的增删改查在管理端维护
    async with _client_for(platform_admin) as c:
        r = await c.patch(f"{API}/projects/{project_id}", json={"description": "by-admin"})
        assert r.status_code == 200, r.text
    async with _client_for(owner) as c:
        r = await c.patch(f"{API}/projects/{project_id}", json={"description": "by-owner"})
        assert r.status_code == 200, r.text

    # 列表可见性：非成员只看到默认项目，平台管理员看全部
    # outsider 上一步已被加成 viewer，这里另起一个从未入项目的成员
    stranger = await _mk_user(db_session, "user", "stranger")
    async with _client_for(stranger) as c:
        r = await c.get(f"{API}/projects")
        items = r.json()["data"]
        assert project_id not in [p["id"] for p in items]
        assert [p["id"] for p in items if p["is_default"]], "普通成员至少能看到默认项目"
    async with _client_for(platform_admin) as c:
        r = await c.get(f"{API}/projects")
        ids = [p["id"] for p in r.json()["data"]]
        assert project_id in ids


@pytest.mark.asyncio
async def test_archived_project_readonly(db_session, test_user_fixture):
    owner = test_user_fixture

    async with _client_for(owner) as c:
        r = await c.post(f"{API}/projects", json={"title": "t"})
        assert r.status_code == 200, r.text
        project_id = r.json()["data"]["id"]

        r = await c.patch(f"{API}/projects/{project_id}", json={"status": "archived"})
        assert r.status_code == 200, r.text

        # 归档后：元数据编辑、决策写入全部拒绝（errors.project.archived）
        r = await c.patch(f"{API}/projects/{project_id}", json={"description": "x"})
        assert r.status_code == 400
        assert "archived" in str(r.json())

        r = await c.post(f"{API}/projects/{project_id}/decisions",
                         json={"content": "x", "decided_by": owner.id})
        assert r.status_code == 400
        assert "archived" in str(r.json())
