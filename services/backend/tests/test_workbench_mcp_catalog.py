"""GET /workbench/mcp-servers —— 智能体市场「MCP 连接」栏的数据源。

MCP 没有全局目录，只以「某个智能体的一条配置」存在，所以这个接口把各智能体已配置的
MCP 聚合成一份清单。这里盯三件事：同一个连接不重复列、看不见的实例的 MCP 不外泄、
软删除的行不出现。
"""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.cluster import Cluster
from app.models.instance import Instance
from app.models.instance_mcp_server import InstanceMcpServer
from app.models.user import User


async def _make_instance(
    db: AsyncSession,
    cluster: Cluster,
    owner: User,
    *,
    name: str,
    visibility: str = "private",
) -> Instance:
    inst = Instance(
        name=name,
        slug=f"inst-{uuid.uuid4().hex[:8]}",
        cluster_id=cluster.id,
        namespace="test-ns",
        image_version="v1",
        created_by=owner.id,
        agent_visibility=visibility,
    )
    db.add(inst)
    await db.commit()
    await db.refresh(inst)
    return inst


def _mcp(instance_id: str, name: str, *, command: str = "npx server-filesystem", active: bool = True) -> InstanceMcpServer:
    return InstanceMcpServer(
        instance_id=instance_id,
        name=name,
        transport="stdio",
        command=command,
        is_active=active,
    )


@pytest.mark.asyncio
async def test_same_mcp_on_two_agents_merges_into_one_row(
    portal_client: AsyncClient,
    db_session: AsyncSession,
    test_instance_fixture: Instance,
    test_cluster_fixture: Cluster,
    test_user_fixture: User,
):
    """两位员工装了同一个 MCP：合成一条，使用者列两个。"""
    second = await _make_instance(
        db_session, test_cluster_fixture, test_user_fixture,
        name="second-instance", visibility="global",
    )
    db_session.add(_mcp(test_instance_fixture.id, "filesystem"))
    db_session.add(_mcp(second.id, "filesystem"))
    await db_session.commit()

    resp = await portal_client.get("/api/v1/workbench/mcp-servers")
    assert resp.status_code == 200
    items = resp.json()["data"]

    rows = [i for i in items if i["name"] == "filesystem"]
    assert len(rows) == 1
    assert {inst["name"] for inst in rows[0]["instances"]} == {
        test_instance_fixture.name, second.name,
    }
    assert rows[0]["active_count"] == 2
    assert rows[0]["target"] == "npx server-filesystem"


@pytest.mark.asyncio
async def test_different_target_is_a_different_connection(
    portal_client: AsyncClient,
    db_session: AsyncSession,
    test_instance_fixture: Instance,
    test_cluster_fixture: Cluster,
    test_user_fixture: User,
):
    """同名但连的不是一个东西：不能并成一条。"""
    second = await _make_instance(
        db_session, test_cluster_fixture, test_user_fixture,
        name="second-instance", visibility="global",
    )
    db_session.add(_mcp(test_instance_fixture.id, "search", command="npx server-a"))
    db_session.add(_mcp(second.id, "search", command="npx server-b"))
    await db_session.commit()

    resp = await portal_client.get("/api/v1/workbench/mcp-servers")
    rows = [i for i in resp.json()["data"] if i["name"] == "search"]
    assert len(rows) == 2
    assert {r["target"] for r in rows} == {"npx server-a", "npx server-b"}


@pytest.mark.asyncio
async def test_hidden_instance_and_deleted_rows_stay_out(
    portal_client: AsyncClient,
    db_session: AsyncSession,
    test_instance_fixture: Instance,
    test_cluster_fixture: Cluster,
):
    """看不到的实例的 MCP 不外泄；软删除的配置也不出现。"""
    stranger = User(name="stranger", email=f"stranger-{uuid.uuid4().hex[:8]}@example.com")
    db_session.add(stranger)
    await db_session.commit()
    await db_session.refresh(stranger)

    # 别人的私有实例：当前用户不是成员，也没开组织内共享。
    hidden = await _make_instance(
        db_session, test_cluster_fixture, stranger, name="hidden-instance",
    )
    db_session.add(_mcp(hidden.id, "secret-mcp"))

    gone = _mcp(test_instance_fixture.id, "removed-mcp")
    db_session.add(gone)
    await db_session.commit()
    gone.soft_delete()
    await db_session.commit()

    resp = await portal_client.get("/api/v1/workbench/mcp-servers")
    names = {i["name"] for i in resp.json()["data"]}
    assert "secret-mcp" not in names
    assert "removed-mcp" not in names
