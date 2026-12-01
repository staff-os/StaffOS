"""GET /platform-overview 的响应契约。

概览页只读，价值全在「无法连接集群时也能打开」——所以这里重点盯两件事：
口径（谁算进合计、谁不算）和不碰 k8s。
"""

import uuid

import pytest

from app.core.security import get_current_user
from app.main import app
from app.models.cluster import Cluster
from app.models.instance import Instance, InstanceStatus
from app.models.user import User


@pytest.fixture
def as_admin(test_user_fixture: User):
    test_user_fixture.role = "admin"
    app.dependency_overrides[get_current_user] = lambda: test_user_fixture
    yield test_user_fixture
    app.dependency_overrides.pop(get_current_user, None)


async def _seed_instance(db, cluster_id: str, user_id: str, *, status: str, **kw) -> Instance:
    inst = Instance(
        name=f"inst-{uuid.uuid4().hex[:6]}",
        slug=f"slug-{uuid.uuid4().hex[:8]}",
        cluster_id=cluster_id,
        namespace="ns",
        image_version="v1",
        created_by=user_id,
        status=status,
        **kw,
    )
    db.add(inst)
    await db.commit()
    return inst


@pytest.mark.asyncio
async def test_overview_counts_and_resource_totals(
    client, db_session, as_admin, test_cluster_fixture: Cluster,
):
    await _seed_instance(
        db_session, test_cluster_fixture.id, as_admin.id,
        status=InstanceStatus.running.value,
        cpu_request="2000m", mem_request="4Gi", storage_size="80Gi", runtime="qwenpaw",
    )
    # 已删除状态的实例不该再占资源账
    await _seed_instance(
        db_session, test_cluster_fixture.id, as_admin.id,
        status=InstanceStatus.deleting.value,
        cpu_request="8000m", mem_request="32Gi", storage_size="500Gi", runtime="qwenpaw",
    )
    failed = await _seed_instance(
        db_session, test_cluster_fixture.id, as_admin.id,
        status=InstanceStatus.failed.value,
        cpu_request="1000m", mem_request="2Gi", storage_size="40Gi", runtime="hermes",
    )

    resp = await client.get("/api/v1/platform-overview")
    assert resp.status_code == 200
    data = resp.json()["data"]

    assert data["instances"]["total"] == 3
    assert data["instances"]["running"] == 1
    assert data["instances"]["failed"] == 1
    assert data["instances"]["by_status"][InstanceStatus.deleting.value] == 1
    assert data["instances"]["by_runtime"] == {"qwenpaw": 2, "hermes": 1}

    # deleting 的那台被排掉，failed 的仍在（k8s 里还占着资源，删干净前得看得见）
    assert data["resources"]["cpu_cores"] == pytest.approx(3.0)
    assert data["resources"]["mem_bytes"] == 6 * 1024 ** 3
    assert data["resources"]["storage_bytes"] == 120 * 1024 ** 3

    # 软删的实例整个不算
    failed.soft_delete()
    await db_session.commit()
    again = (await client.get("/api/v1/platform-overview")).json()["data"]
    assert again["instances"]["total"] == 2
    assert again["resources"]["cpu_cores"] == pytest.approx(2.0)


@pytest.mark.asyncio
async def test_overview_buckets_null_cluster_health_as_unknown(
    client, db_session, as_admin, test_cluster_fixture: Cluster,
):
    """从没体检过的集群 health_status 为 NULL，得归到 unknown 而不是字符串 "None"。"""
    assert test_cluster_fixture.health_status is None

    data = (await client.get("/api/v1/platform-overview")).json()["data"]
    assert data["clusters"]["total"] == 1
    assert data["clusters"]["by_health"] == {"unknown": 1}


@pytest.mark.asyncio
async def test_overview_requires_admin(client, test_user_fixture: User):
    test_user_fixture.role = "user"
    test_user_fixture.is_super_admin = False
    app.dependency_overrides[get_current_user] = lambda: test_user_fixture
    try:
        resp = await client.get("/api/v1/platform-overview")
        assert resp.status_code == 403
    finally:
        app.dependency_overrides.pop(get_current_user, None)
