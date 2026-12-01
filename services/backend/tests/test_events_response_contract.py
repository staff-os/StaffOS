from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core.security import get_current_user
from app.main import app
from app.models import Base
from app.models.user import User
from tests.conftest import TEST_DATABASE_URL  # 受 TEST_DATABASE_URL 环境变量覆盖

engine = create_async_engine(TEST_DATABASE_URL, echo=False)
TestSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture(scope="module", autouse=True)
async def setup_db():
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    except Exception:
        yield False
        return

    yield True

    # 不能用 drop_all：instances / projects / workspaces 之间的外键成环，SQLAlchemy
    # 排不出删除顺序。与 conftest 同口径，整个 schema 推倒重建。
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))


@pytest.fixture
async def admin_user(setup_db):
    if not setup_db:
        pytest.skip("test database unavailable")

    suffix = uuid4().hex[:8]
    user = User(
        id=f"user-events-{suffix}",
        name="Events Admin",
        email=f"events-{suffix}@example.com",
        username=f"events-{suffix}",
        password_hash="x",
        role="admin",
    )
    async with TestSessionLocal() as db:
        db.add(user)
        await db.commit()
    return user


@pytest.mark.asyncio
async def test_admin_events_recent_returns_api_response_for_non_k8s_cluster(client, admin_user):
    user = admin_user
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        with patch(
            "app.api.events.cluster_service.get_cluster",
            new=AsyncMock(return_value=SimpleNamespace(is_k8s=False)),
        ):
            response = await client.get("/api/v1/admin/events/recent", params={"cluster_id": "cluster-1"})
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert response.status_code == 200
    assert response.json() == {
        "code": 0,
        "error_code": None,
        "message_key": None,
        "message": "success",
        "data": [],
    }


@pytest.mark.asyncio
async def test_portal_events_recent_returns_api_response_for_non_k8s_cluster(client):
    user = SimpleNamespace(id="user-portal")

    app.dependency_overrides[get_current_user] = lambda: user
    try:
        with patch(
            "app.api.portal.events.cluster_service.get_cluster",
            new=AsyncMock(return_value=SimpleNamespace(is_k8s=False)),
        ):
            response = await client.get("/api/v1/events/recent", params={"cluster_id": "cluster-1"})
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert response.status_code == 200
    assert response.json() == {
        "code": 0,
        "error_code": None,
        "message_key": None,
        "message": "success",
        "data": [],
    }
