"""Portal MCP Server management — with instance permission checks."""

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db
from app.core.security import get_current_user
from app.models.base import not_deleted
from app.models.instance import Instance
from app.models.instance_mcp_server import InstanceMcpServer
from app.models.instance_member import InstanceRole
from app.models.user import User
from app.schemas.mcp import (
    McpServerCreate,
    McpServerInfo,
    McpServerUpdate,
    McpToolTestRequest,
)
from app.services import instance_member_service, mcp_tool_service
from app.services.mcp_config_sync_service import sync_mcp_config

logger = logging.getLogger(__name__)
router = APIRouter()


def _ok(data=None, message: str = "success"):
    return {"code": 0, "message": message, "data": data}


def _mcp_http_error(status_code: int, error_code: int, message_key: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={
            "error_code": error_code,
            "message_key": message_key,
            "message": message,
        },
    )


def _mcp_to_info(m: InstanceMcpServer) -> dict:
    return McpServerInfo(
        id=m.id, instance_id=m.instance_id, name=m.name,
        transport=m.transport, command=m.command, url=m.url,
        args=m.args, env=m.env, headers=m.headers, is_active=m.is_active,
        source=m.source, source_gene_id=m.source_gene_id,
        created_at=m.created_at,
    ).model_dump()


@router.get("/{instance_id}/mcp-servers")
async def list_mcp_servers(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.viewer, db
    )
    result = await db.execute(
        select(InstanceMcpServer).where(
            InstanceMcpServer.instance_id == instance_id,
            not_deleted(InstanceMcpServer),
        )
    )
    items = [_mcp_to_info(m) for m in result.scalars().all()]
    return _ok(items)


@router.post("/{instance_id}/mcp-servers")
async def create_mcp_server(
    instance_id: str, body: McpServerCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    inst_q = await db.execute(
        select(Instance).where(Instance.id == instance_id, not_deleted(Instance))
    )
    if not inst_q.scalar_one_or_none():
        raise _mcp_http_error(404, 40470, "errors.instance.not_found", "实例不存在")

    mcp = InstanceMcpServer(
        id=str(uuid.uuid4()),
        instance_id=instance_id,
        name=body.name,
        transport=body.transport,
        command=body.command,
        url=body.url,
        args=body.args,
        env=body.env,
        headers=body.headers,
    )
    db.add(mcp)
    await db.commit()
    await db.refresh(mcp)
    sync_result = await sync_mcp_config(instance_id, db)
    return _ok({**_mcp_to_info(mcp), "sync_status": sync_result.message})


@router.put("/{instance_id}/mcp-servers/{mcp_id}")
async def update_mcp_server(
    instance_id: str, mcp_id: str, body: McpServerUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    result = await db.execute(
        select(InstanceMcpServer).where(
            InstanceMcpServer.id == mcp_id,
            InstanceMcpServer.instance_id == instance_id,
            not_deleted(InstanceMcpServer),
        )
    )
    mcp = result.scalar_one_or_none()
    if not mcp:
        raise _mcp_http_error(404, 40471, "errors.mcp.server_not_found", "MCP 服务不存在")
    for field in ("name", "transport", "command", "url", "args", "env", "headers", "is_active"):
        val = getattr(body, field, None)
        if val is not None:
            setattr(mcp, field, val)
    await db.commit()
    sync_result = await sync_mcp_config(instance_id, db)
    return _ok({**_mcp_to_info(mcp), "sync_status": sync_result.message})


@router.post("/{instance_id}/mcp-servers/sync")
async def sync_mcp_servers(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.viewer, db
    )
    result = await sync_mcp_config(instance_id, db)
    return _ok({"written": result.written, "count": result.count, "message": result.message})


@router.delete("/{instance_id}/mcp-servers/{mcp_id}")
async def delete_mcp_server(
    instance_id: str, mcp_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    result = await db.execute(
        select(InstanceMcpServer).where(
            InstanceMcpServer.id == mcp_id,
            InstanceMcpServer.instance_id == instance_id,
            not_deleted(InstanceMcpServer),
        )
    )
    mcp = result.scalar_one_or_none()
    if not mcp:
        raise _mcp_http_error(404, 40471, "errors.mcp.server_not_found", "MCP 服务不存在")
    mcp.soft_delete()
    await db.commit()
    sync_result = await sync_mcp_config(instance_id, db)
    return _ok(message=sync_result.message)


@router.get("/{instance_id}/mcp-servers/{mcp_id}/tools")
async def list_mcp_tools(
    instance_id: str, mcp_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """获取 MCP Server 提供的工具列表。"""
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.viewer, db
    )
    result = await db.execute(
        select(InstanceMcpServer).where(
            InstanceMcpServer.id == mcp_id,
            InstanceMcpServer.instance_id == instance_id,
            not_deleted(InstanceMcpServer),
        )
    )
    mcp = result.scalar_one_or_none()
    if not mcp:
        raise _mcp_http_error(404, 40471, "errors.mcp.server_not_found", "MCP 服务不存在")
    try:
        tools = await mcp_tool_service.list_tools(mcp)
        return _ok([t.model_dump() for t in tools])
    except Exception as e:
        logger.warning("list_mcp_tools: instance=%s mcp=%s error=%s", instance_id, mcp_id, e)
        raise _mcp_http_error(
            503, 50370, "errors.mcp.connect_failed",
            f"连接 MCP 服务失败：{e}。请检查配置是否正确。",
        )


@router.post("/{instance_id}/mcp-servers/{mcp_id}/tools/{tool_name}/test")
async def test_mcp_tool(
    instance_id: str, mcp_id: str, tool_name: str,
    body: McpToolTestRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """测试调用 MCP Server 的指定工具。"""
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )
    result = await db.execute(
        select(InstanceMcpServer).where(
            InstanceMcpServer.id == mcp_id,
            InstanceMcpServer.instance_id == instance_id,
            not_deleted(InstanceMcpServer),
        )
    )
    mcp = result.scalar_one_or_none()
    if not mcp:
        raise _mcp_http_error(404, 40471, "errors.mcp.server_not_found", "MCP 服务不存在")
    try:
        test_result = await mcp_tool_service.test_tool(mcp, tool_name, body.arguments)
        return _ok(test_result.model_dump())
    except Exception as e:
        logger.warning("test_mcp_tool: instance=%s mcp=%s tool=%s error=%s", instance_id, mcp_id, tool_name, e)
        raise _mcp_http_error(
            503, 50371, "errors.mcp.tool_call_failed",
            f"工具调用失败：{e}。请检查 MCP 服务和参数是否正确。",
        )
