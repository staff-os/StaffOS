"""AI员工关联知识库 — 权限与 service 测试。"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core.exceptions import ForbiddenError
from app.core.security import AuthActor, _auth_actor
from app.models.cluster import Cluster
from app.models.instance import Instance
from app.models.knowledge import KnowledgeBase
from app.models.user import User
from app.services.knowledge import kb_service, permissions
from tests.conftest import TEST_DATABASE_URL  # 受 TEST_DATABASE_URL 环境变量覆盖

engine = create_async_engine(TEST_DATABASE_URL, echo=False)
TestSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture
async def require_test_db():
    try:
        async with engine.connect():
            yield
    except Exception:
        pytest.skip("PostgreSQL test database is not available")


def _uid(prefix: str) -> str:
    """Generate a unique short ID for a test entity, safe across repeated runs."""
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def _seed(db: AsyncSession) -> User:
    user = User(id=_uid("user"), name="T", username=_uid("user"))
    db.add(user)
    await db.commit()
    return user


async def _link_agent(db: AsyncSession, kb_id: str, instance_id: str) -> None:
    """Insert a KnowledgeBaseAgent row bypassing FK check (instance need not exist).

    Uses SET LOCAL session_replication_role=replica so the test does not need
    a real instances row. SET LOCAL applies only to the current transaction.
    """
    await db.execute(text("SET LOCAL session_replication_role = replica"))
    await db.execute(
        text(
            "INSERT INTO knowledge_base_agents (id, kb_id, instance_id, deleted_at)"
            " VALUES (:id, :kb_id, :instance_id, NULL)"
        ),
        {"id": str(uuid.uuid4()), "kb_id": kb_id, "instance_id": instance_id},
    )


async def test_agent_can_read_linked_private_kb(require_test_db):
    inst_id = _uid("inst")
    async with TestSessionLocal() as db:
        user = await _seed(db)
        kb = KnowledgeBase(
            name="Private KB", description="",
            visibility="private", created_by=user.id,
        )
        db.add(kb)
        other = User(id=_uid("user"), name="O", username=_uid("user"))
        db.add(other)
        await db.flush()
        await db.flush()
        await _link_agent(db, kb.id, inst_id)
        await db.commit()

        token = _auth_actor.set(AuthActor("agent", inst_id, "Bot"))
        try:
            assert await permissions.can_read_kb(db, kb, other) is True
        finally:
            _auth_actor.reset(token)


async def test_agent_cannot_read_unlinked_kb(require_test_db):
    inst_id = _uid("inst")
    async with TestSessionLocal() as db:
        user = await _seed(db)
        kb = KnowledgeBase(
            name="Private KB Unlinked", description="",
            visibility="private", created_by=user.id,
        )
        db.add(kb)
        other = User(id=_uid("user"), name="O", username=_uid("user"))
        db.add(other)
        await db.flush()
        await db.commit()
        # No _link_agent call — agent has no association with this KB

        token = _auth_actor.set(AuthActor("agent", inst_id, "Bot"))
        try:
            assert await permissions.can_read_kb(db, kb, other) is False
        finally:
            _auth_actor.reset(token)


async def test_list_visible_includes_agent_linked(require_test_db):
    inst_id = _uid("inst")
    async with TestSessionLocal() as db:
        user = await _seed(db)
        kb = KnowledgeBase(
            name="Linked KB", description="",
            visibility="private", created_by=user.id,
        )
        db.add(kb)
        other = User(id=_uid("user"), name="O", username=_uid("user"))
        db.add(other)
        await db.flush()
        await db.flush()
        await _link_agent(db, kb.id, inst_id)
        await db.commit()

        token = _auth_actor.set(AuthActor("agent", inst_id, "Bot"))
        try:
            visible = await permissions.list_visible_kb_ids(db, other)
            assert visible is not None
            assert kb.id in visible
        finally:
            _auth_actor.reset(token)


async def test_agent_cannot_read_owner_unlinked_kb(require_test_db):
    """owner 自己创建的 KB，未关联时 AI员工也不可读（不继承 owner 身份）。"""
    inst_id = _uid("inst")
    async with TestSessionLocal() as db:
        owner = await _seed(db)
        kb = KnowledgeBase(
            name="Owner Private", description="",
            visibility="private", created_by=owner.id,
        )
        db.add(kb)
        await db.commit()

        token = _auth_actor.set(AuthActor("agent", inst_id, "Bot"))
        try:
            assert await permissions.can_read_kb(db, kb, owner) is False
        finally:
            _auth_actor.reset(token)


async def test_agent_cannot_read_unlinked_global_kb(require_test_db):
    """组织内 global 库未关联时 AI员工不可读。"""
    inst_id = _uid("inst")
    async with TestSessionLocal() as db:
        owner = await _seed(db)
        kb = KnowledgeBase(
            name="Global KB", description="",
            visibility="global", created_by=owner.id,
        )
        db.add(kb)
        await db.commit()

        token = _auth_actor.set(AuthActor("agent", inst_id, "Bot"))
        try:
            assert await permissions.can_read_kb(db, kb, owner) is False
        finally:
            _auth_actor.reset(token)


async def test_agent_with_platform_admin_owner_still_scoped(require_test_db):
    """owner 是平台管理员时，AI员工仍只能看到关联的 KB。"""
    inst_id = _uid("inst")
    async with TestSessionLocal() as db:
        admin = User(id=_uid("user"), name="A", username=_uid("user"), role="admin")
        db.add(admin)
        await db.flush()
        linked = KnowledgeBase(name="Linked", description="",
                               visibility="global", created_by=admin.id)
        other = KnowledgeBase(name="Other", description="",
                              visibility="global", created_by=admin.id)
        db.add_all([linked, other])
        await db.flush()
        await _link_agent(db, linked.id, inst_id)
        await db.commit()

        token = _auth_actor.set(AuthActor("agent", inst_id, "Bot"))
        try:
            assert await permissions.can_read_kb(db, linked, admin) is True
            assert await permissions.can_read_kb(db, other, admin) is False
            visible = await permissions.list_visible_kb_ids(db, admin)
            # 平台管理员直通返回 None 的分支不应命中 agent
            assert visible is not None
            assert set(visible) == {linked.id}
        finally:
            _auth_actor.reset(token)


async def test_agent_write_requires_link(require_test_db):
    """AI员工对未关联 KB 无写权限；关联后按 owner 写权限判定。"""
    inst_id = _uid("inst")
    async with TestSessionLocal() as db:
        owner = await _seed(db)
        linked = KnowledgeBase(name="W Linked", description="",
                               visibility="global", created_by=owner.id)
        unlinked = KnowledgeBase(name="W Unlinked", description="",
                                 visibility="global", created_by=owner.id)
        db.add_all([linked, unlinked])
        await db.flush()
        await _link_agent(db, linked.id, inst_id)
        await db.commit()

        token = _auth_actor.set(AuthActor("agent", inst_id, "Bot"))
        try:
            assert await permissions.can_write_kb(db, unlinked, owner) is False
            assert await permissions.can_write_kb(db, linked, owner) is True
        finally:
            _auth_actor.reset(token)


async def _seed_instance(db: AsyncSession, user: User) -> Instance:
    """Seed a minimal real Instance (AI员工) + its required Cluster parent."""
    cluster = Cluster(
        id=_uid("clu"), name="Test Cluster", created_by=user.id,
    )
    db.add(cluster)
    await db.flush()
    inst = Instance(
        id=_uid("inst"), name="Test Bot", slug=_uid("bot"),
        cluster_id=cluster.id, namespace=f"ns-{_uid('n')}",
        image_version="v1", created_by=user.id,
    )
    db.add(inst)
    await db.flush()
    return inst


async def test_set_agent_links_diff(require_test_db):
    async with TestSessionLocal() as db:
        user = await _seed(db)
        inst = await _seed_instance(db, user)
        kb_a = KnowledgeBase(name="A", description="",
                             visibility="global", created_by=user.id)
        kb_b = KnowledgeBase(name="B", description="",
                             visibility="global", created_by=user.id)
        db.add_all([kb_a, kb_b])
        await db.commit()

        await kb_service.set_agent_links(db, inst.id, [kb_a.id], user)
        kbs = await kb_service.list_agent_kbs(db, inst.id, user)
        assert {k.id for k in kbs} == {kb_a.id}

        await kb_service.set_agent_links(db, inst.id, [kb_b.id], user)
        kbs = await kb_service.list_agent_kbs(db, inst.id, user)
        assert {k.id for k in kbs} == {kb_b.id}


async def test_set_agent_links_rejects_unreadable_kb(require_test_db):
    async with TestSessionLocal() as db:
        owner = await _seed(db)
        inst = await _seed_instance(db, owner)
        other = User(id=_uid("user"), name="O", username=_uid("user"))
        db.add(other)
        await db.flush()
        priv = KnowledgeBase(name="Priv", description="",
                             visibility="private", created_by=owner.id)
        db.add(priv)
        await db.commit()

        with pytest.raises(ForbiddenError):
            await kb_service.set_agent_links(db, inst.id, [priv.id], other)
