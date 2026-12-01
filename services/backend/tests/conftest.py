"""Shared test fixtures."""

import os
import uuid
from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core.deps import get_db
from app.core.security import get_current_user
from app.main import app
from app.models import Base
from app.models.agent_run import AgentRun
from app.models.agent_run_event import AgentRunEvent
from app.models.cluster import Cluster
from app.models.instance import Instance
from app.models.instance_member import InstanceMember, InstanceRole
from app.models.user import User
from app.models.workbench_session import WorkbenchSession
from app.models.workspace import Workspace

# 允许用 TEST_DATABASE_URL 覆盖：本机 5432 常被别的项目的开发库占着，
# 临时起一个测试库换个端口就能跑，不必去动别人的容器。
TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://staffos:staffos@localhost:5432/staffos_test",
)

engine = create_async_engine(TEST_DATABASE_URL, echo=False)
TestSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

# Override the global async_session_factory so endpoints that bypass `Depends(get_db)`
# (e.g. the SSE stream in workbench /chat) also use the test database.
from app.core import deps as _deps  # noqa: E402

_deps.async_session_factory = TestSessionLocal
_deps.engine = engine

# Modules that captured the factory at import-time need to be patched too.
from app.api.portal import workbench as _portal_workbench  # noqa: E402

_portal_workbench.async_session_factory = TestSessionLocal

from app.api.portal import triage as _portal_triage  # noqa: E402

_portal_triage.async_session_factory = TestSessionLocal

from app.api import external as _external_api  # noqa: E402

_external_api.async_session_factory = TestSessionLocal


@pytest_asyncio.fixture(autouse=True)
async def setup_db():
    try:
        async with engine.begin() as conn:
            # 全新的库（如 CI 的 PostgreSQL 服务容器）还没有 vector 扩展，必须先建，
            # 否则 create_all 在 vector 列上失败，又被下面的 except 吞掉，所有 DB 用例报错
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.create_all)
    except Exception:
        # CI / local 环境未提供测试库时，跳过数据库初始化，允许无 DB 的基础测试继续执行
        yield
        return

    yield

    # 不能用 metadata.drop_all：instances / projects / workspaces 之间的外键成环，
    # SQLAlchemy 排不出删除顺序，只会抛 CircularDependencyError。整个 schema 推倒
    # 重建最省事，也保证每个用例都从空库开始 —— 去掉组织维度后很多唯一键升级成了
    # 全站级（system_llm_keys.provider、默认项目等），残留数据会直接撞唯一约束。
    try:
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    finally:
        await engine.dispose()


async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


app.dependency_overrides[get_db] = override_get_db


@pytest.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest_asyncio.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


@pytest_asyncio.fixture
async def test_user_fixture(db_session: AsyncSession) -> User:
    user = User(
        name="tester",
        email=f"tester-{uuid.uuid4().hex[:8]}@example.com",
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


@pytest_asyncio.fixture
async def test_workspace_fixture(
    db_session: AsyncSession,
    test_user_fixture: User,
) -> Workspace:
    ws = Workspace(
        name="test ws",
        created_by=test_user_fixture.id,
    )
    db_session.add(ws)
    await db_session.commit()
    await db_session.refresh(ws)
    return ws


@pytest_asyncio.fixture
async def test_cluster_fixture(
    db_session: AsyncSession,
    test_user_fixture: User,
) -> Cluster:
    c = Cluster(
        name=f"test-cluster-{uuid.uuid4().hex[:8]}",
        created_by=test_user_fixture.id,
    )
    db_session.add(c)
    await db_session.commit()
    await db_session.refresh(c)
    return c


@pytest_asyncio.fixture
async def test_instance_fixture(
    db_session: AsyncSession,
    test_user_fixture: User,
    test_cluster_fixture: Cluster,
) -> Instance:
    inst = Instance(
        name="test-instance",
        slug=f"inst-{uuid.uuid4().hex[:8]}",
        cluster_id=test_cluster_fixture.id,
        namespace="test-ns",
        image_version="v1",
        created_by=test_user_fixture.id,
    )
    db_session.add(inst)
    await db_session.commit()
    await db_session.refresh(inst)
    # 与生产一致：deploy_service 建完实例会给创建者写一条 admin 成员行。
    # 没有它，私有实例的创建者在 check_instance_access 里会被判 403。
    db_session.add(InstanceMember(
        instance_id=inst.id, user_id=test_user_fixture.id, role=InstanceRole.admin,
    ))
    await db_session.commit()
    return inst


@pytest_asyncio.fixture
async def workbench_session_fixture(
    db_session: AsyncSession,
    test_user_fixture: User,
    test_workspace_fixture: Workspace,
    test_instance_fixture: Instance,
) -> WorkbenchSession:
    s = WorkbenchSession(
        workspace_id=test_workspace_fixture.id,
        user_id=test_user_fixture.id,
        instance_id=test_instance_fixture.id,
        conversation_id=None,
        title="test session",
        status="active",
    )
    db_session.add(s)
    await db_session.commit()
    await db_session.refresh(s)
    return s


@pytest_asyncio.fixture
async def portal_client(
    test_user_fixture: User,
) -> AsyncGenerator[AsyncClient, None]:
    """HTTP client with get_current_user dependency overridden to test_user_fixture."""
    app.dependency_overrides[get_current_user] = lambda: test_user_fixture
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest_asyncio.fixture
async def agent_run_fixture(
    db_session: AsyncSession,
    workbench_session_fixture: WorkbenchSession,
) -> AgentRun:
    r = AgentRun(
        session_id=workbench_session_fixture.id,
        user_id=workbench_session_fixture.user_id,
        instance_id=workbench_session_fixture.instance_id,
        goal="t",
        status="running",
        model="opus-4.7",
    )
    db_session.add(r)
    await db_session.commit()
    await db_session.refresh(r)
    return r


@pytest_asyncio.fixture
async def agent_run_with_events_fixture(
    db_session: AsyncSession,
    agent_run_fixture: AgentRun,
) -> tuple[AgentRun, int]:
    for i in range(1, 6):
        db_session.add(AgentRunEvent(
            run_id=agent_run_fixture.id,
            event_id=i,
            type="step.started",
            payload={
                "type": "step.started",
                "event_id": i,
                "run_id": agent_run_fixture.id,
                "ts": "2026-05-25T14:02:00Z",
                "step_id": f"s{i}",
            },
        ))
    await db_session.commit()
    return agent_run_fixture, 5


@pytest.fixture
def mock_tunnel_chat_stream(monkeypatch, test_instance_fixture: Instance):
    """Replace tunnel_adapter.send_chat_request with a preset chunk sequence."""
    def _install(chunks=None, raise_=None):
        from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType

        async def fake_stream():
            if raise_:
                raise raise_
            for c in (chunks or []):
                yield TunnelMessage(
                    type=TunnelMessageType.CHAT_RESPONSE_CHUNK, payload=c,
                )
            yield TunnelMessage(
                type=TunnelMessageType.CHAT_RESPONSE_DONE, payload={},
            )

        async def fake_send(instance_id, messages, **kw):
            return fake_stream()

        from app.services.tunnel import tunnel_adapter
        monkeypatch.setattr(tunnel_adapter, "send_chat_request", fake_send)
        # connected_instances is a property; patch the underlying set.
        monkeypatch.setattr(
            type(tunnel_adapter), "connected_instances",
            property(lambda self: {test_instance_fixture.id}),
        )
    return _install


@pytest.fixture
def mock_tunnel_chat_messages(monkeypatch, test_instance_fixture: Instance):
    """Like mock_tunnel_chat_stream but accepts raw (type, payload) tuples so
    tests can inject arbitrary tunnel message types (e.g. agent_event). A
    trailing CHAT_RESPONSE_DONE is appended automatically unless present."""
    def _install(messages):
        from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType

        async def fake_stream():
            saw_terminal = False
            for mtype, payload in messages:
                if mtype in (
                    TunnelMessageType.CHAT_RESPONSE_DONE,
                    TunnelMessageType.CHAT_RESPONSE_ERROR,
                ):
                    saw_terminal = True
                yield TunnelMessage(type=mtype, payload=payload)
            if not saw_terminal:
                yield TunnelMessage(type=TunnelMessageType.CHAT_RESPONSE_DONE, payload={})

        async def fake_send(instance_id, messages_arg, **kw):
            return fake_stream()

        from app.services.tunnel import tunnel_adapter
        monkeypatch.setattr(tunnel_adapter, "send_chat_request", fake_send)
        monkeypatch.setattr(
            type(tunnel_adapter), "connected_instances",
            property(lambda self: {test_instance_fixture.id}),
        )
    return _install
