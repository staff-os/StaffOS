"""MCP Server 列表接口：ORM 列名与序列化字段必须对得上。

``instance_mcp_servers`` 使用历史列名 ``source_gene_id``，序列化和写入必须与 ORM 映射一致。
两处 ``_mcp_to_info`` 取属性即 AttributeError（只要实例配了 MCP，列表接口就 500），
``_inject_mcp_servers`` 构造模型即 TypeError（manifest 声明 mcp_servers 的技能装不上）。
三处都是运行到那一行才炸，导入期与类型检查都拦不住，所以在这里钉死。
"""

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.instance import Instance
from app.models.instance_mcp_server import InstanceMcpServer

_MCP_URL = "/api/v1/instances/{iid}/mcp-servers"


async def test_list_mcp_servers_carries_source_gene_id(
    portal_client,
    db_session: AsyncSession,
    test_instance_fixture: Instance,
):
    """配了 MCP 的实例要能正常列出，且 source_gene_id 原样带出来。"""
    db_session.add(InstanceMcpServer(
        instance_id=test_instance_fixture.id,
        name="fetch",
        transport="stdio",
        command="npx",
        args={"argv": ["-y", "mcp-fetch"]},
        source="skill",
        source_gene_id="skill-42",
    ))
    await db_session.commit()

    resp = await portal_client.get(_MCP_URL.format(iid=test_instance_fixture.id))

    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    items = body["data"]
    assert len(items) == 1
    assert items[0]["name"] == "fetch"
    assert items[0]["source"] == "skill"
    assert items[0]["source_gene_id"] == "skill-42"


async def test_skill_manifest_injection_writes_source_gene_id(
    portal_client,
    db_session: AsyncSession,
    test_instance_fixture: Instance,
):
    """技能 manifest 里的 mcp_servers 要能落库，并在列表里指回来源技能。"""
    from app.services.skill_service import _inject_mcp_servers

    await _inject_mcp_servers(
        db_session, test_instance_fixture.id, "skill-7",
        [{"name": "playwright", "transport": "stdio", "command": "npx"}],
    )
    await db_session.commit()

    resp = await portal_client.get(_MCP_URL.format(iid=test_instance_fixture.id))

    assert resp.status_code == 200
    items = resp.json()["data"]
    assert [(i["name"], i["source"], i["source_gene_id"]) for i in items] == [
        ("playwright", "skill", "skill-7"),
    ]


def test_admin_mcp_serializer_reads_the_real_column():
    """管理端走另一份 ``_mcp_to_info``，同样只在有数据时才踩到，这里不进库直接构造。"""
    from app.api.mcp import _mcp_to_info

    row = InstanceMcpServer(
        id="mcp-1", instance_id="inst-1", name="fetch", transport="stdio",
        command="npx", url=None, args=None, env=None, headers=None,
        is_active=True, source="skill", source_gene_id="skill-42",
        created_at=datetime(2026, 1, 1),
    )

    assert _mcp_to_info(row)["source_gene_id"] == "skill-42"
