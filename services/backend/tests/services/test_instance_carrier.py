"""共享宿主的载体解析 — app.services.instance_carrier。

客居实例（``host_instance_id`` 非空）在平台侧是一个完整的 Instance，但它没有
自己的容器。凡是要定位容器的操作都得先解析到宿主；解析错了不是报错，而是去
操作一个不存在的容器，或者更糟——操作到邻居头上。这里覆盖解析与四道前置校验。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.models.cluster import Cluster
from app.models.instance import Instance, InstanceStatus
from app.models.user import User
from app.services import instance_carrier


async def _mk_instance(
    db: AsyncSession,
    user: User,
    cluster: Cluster,
    *,
    runtime: str = "qwenpaw",
    status: InstanceStatus = InstanceStatus.running,
    host_instance_id: str | None = None,
    agent_key: str = "default",
) -> Instance:
    inst = Instance(
        name=f"inst-{uuid.uuid4().hex[:6]}",
        slug=f"inst-{uuid.uuid4().hex[:8]}",
        cluster_id=cluster.id,
        namespace="test-ns",
        image_version="v1",
        runtime=runtime,
        status=status,
        host_instance_id=host_instance_id,
        agent_key=agent_key,
        created_by=user.id,
    )
    db.add(inst)
    await db.commit()
    await db.refresh(inst)
    return inst


@pytest.mark.asyncio
async def test_is_guest_reads_host_instance_id():
    assert instance_carrier.is_guest(Instance(host_instance_id=None)) is False
    assert instance_carrier.is_guest(Instance(host_instance_id="")) is False
    assert instance_carrier.is_guest(Instance(host_instance_id="h1")) is True


@pytest.mark.asyncio
async def test_resolve_carrier_returns_self_for_standalone(
    db_session, test_user_fixture, test_cluster_fixture,
):
    """独占容器的实例就是自己的载体，不该多打一次库。"""
    host = await _mk_instance(db_session, test_user_fixture, test_cluster_fixture)
    assert await instance_carrier.resolve_carrier(host, db_session) is host


@pytest.mark.asyncio
async def test_resolve_carrier_returns_host_for_guest(
    db_session, test_user_fixture, test_cluster_fixture,
):
    host = await _mk_instance(db_session, test_user_fixture, test_cluster_fixture)
    guest = await _mk_instance(
        db_session, test_user_fixture, test_cluster_fixture,
        host_instance_id=host.id, agent_key="sales-bot",
    )
    carrier = await instance_carrier.resolve_carrier(guest, db_session)
    assert carrier.id == host.id
    # 容器要按宿主的 slug 定位，用客居自己的 slug 会 exec 到一个不存在的容器
    assert carrier.slug == host.slug


@pytest.mark.asyncio
async def test_resolve_carrier_rejects_missing_host(
    db_session, test_user_fixture, test_cluster_fixture,
):
    """宿主被删干净时必须当场报错，不能静默回落到客居自己的 slug。"""
    guest = await _mk_instance(
        db_session, test_user_fixture, test_cluster_fixture,
        host_instance_id=str(uuid.uuid4()), agent_key="orphan",
    )
    with pytest.raises(NotFoundError):
        await instance_carrier.resolve_carrier(guest, db_session)


@pytest.mark.asyncio
async def test_resolve_carrier_rejects_soft_deleted_host(
    db_session, test_user_fixture, test_cluster_fixture,
):
    host = await _mk_instance(db_session, test_user_fixture, test_cluster_fixture)
    guest = await _mk_instance(
        db_session, test_user_fixture, test_cluster_fixture,
        host_instance_id=host.id, agent_key="sales-bot",
    )
    host.soft_delete()
    await db_session.commit()
    with pytest.raises(NotFoundError):
        await instance_carrier.resolve_carrier(guest, db_session)


@pytest.mark.asyncio
async def test_resolve_carrier_rejects_chained_guest(
    db_session, test_user_fixture, test_cluster_fixture,
):
    """脏数据造成的链式寄生要兜住，否则解析会递归下去。"""
    host = await _mk_instance(db_session, test_user_fixture, test_cluster_fixture)
    middle = await _mk_instance(
        db_session, test_user_fixture, test_cluster_fixture,
        host_instance_id=host.id, agent_key="middle",
    )
    leaf = await _mk_instance(
        db_session, test_user_fixture, test_cluster_fixture,
        host_instance_id=middle.id, agent_key="leaf",
    )
    with pytest.raises(ConflictError):
        await instance_carrier.resolve_carrier(leaf, db_session)


@pytest.mark.asyncio
async def test_list_guests_skips_deleted(
    db_session, test_user_fixture, test_cluster_fixture,
):
    host = await _mk_instance(db_session, test_user_fixture, test_cluster_fixture)
    alive = await _mk_instance(
        db_session, test_user_fixture, test_cluster_fixture,
        host_instance_id=host.id, agent_key="alive",
    )
    gone = await _mk_instance(
        db_session, test_user_fixture, test_cluster_fixture,
        host_instance_id=host.id, agent_key="gone",
    )
    gone.soft_delete()
    await db_session.commit()

    guests = await instance_carrier.list_guests(host.id, db_session)
    assert [g.id for g in guests] == [alive.id]


@pytest.mark.asyncio
async def test_assert_can_host_accepts_running_qwenpaw(
    db_session, test_user_fixture, test_cluster_fixture,
):
    host = await _mk_instance(db_session, test_user_fixture, test_cluster_fixture)
    await instance_carrier.assert_can_host(host, db_session)  # 不抛即通过


@pytest.mark.asyncio
async def test_assert_can_host_rejects_guest_and_non_shareable_and_stopped(
    db_session, test_user_fixture, test_cluster_fixture,
):
    host = await _mk_instance(db_session, test_user_fixture, test_cluster_fixture)

    guest = await _mk_instance(
        db_session, test_user_fixture, test_cluster_fixture,
        host_instance_id=host.id, agent_key="g",
    )
    with pytest.raises(ConflictError):
        await instance_carrier.assert_can_host(guest, db_session)

    # openclaw 一个容器只跑一个 agent，挂客居进去没有隔离可言
    openclaw = await _mk_instance(
        db_session, test_user_fixture, test_cluster_fixture, runtime="openclaw",
    )
    with pytest.raises(ConflictError):
        await instance_carrier.assert_can_host(openclaw, db_session)

    # 宿主还没起来 / 已经挂了的时候挂新 agent，只会挂进一个不存在的进程
    for bad_status in (InstanceStatus.deploying, InstanceStatus.failed):
        not_ready = await _mk_instance(
            db_session, test_user_fixture, test_cluster_fixture, status=bad_status,
        )
        with pytest.raises(ConflictError):
            await instance_carrier.assert_can_host(not_ready, db_session)


@pytest.mark.asyncio
async def test_assert_agent_key_free(
    db_session, test_user_fixture, test_cluster_fixture,
):
    """同宿主内 agent_key 重名会直接覆盖别人的工作区，必须挡在建实例之前。"""
    host = await _mk_instance(db_session, test_user_fixture, test_cluster_fixture)
    await _mk_instance(
        db_session, test_user_fixture, test_cluster_fixture,
        host_instance_id=host.id, agent_key="sales-bot",
    )

    with pytest.raises(ConflictError):
        await instance_carrier.assert_agent_key_free(host.id, "sales-bot", db_session)

    # 换个名字、或换个宿主都不冲突
    await instance_carrier.assert_agent_key_free(host.id, "ops-bot", db_session)
    other_host = await _mk_instance(db_session, test_user_fixture, test_cluster_fixture)
    await instance_carrier.assert_agent_key_free(other_host.id, "sales-bot", db_session)
