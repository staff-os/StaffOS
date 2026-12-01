"""MCP 配置同步服务 — 将平台 DB 中的 InstanceMcpServer 记录同步到引擎配置文件。

同步流程：
1. 从 DB 查询实例的活跃 MCP Server 记录（is_active=True 且未软删除）
2. 按 runtime 获取对应的 ToolStateAdapter
3. 通过 remote_fs 挂载实例文件系统
4. 调用 adapter.write_mcp_servers() 写入引擎配置

同步在以下时机自动触发：
- MCP CRUD 操作后（create / update / delete）
- 实例部署后（deploy_service）
- 技能安装或卸载后（skill_service）

也可通过 API 手动触发：POST /instances/{id}/mcp-servers/sync
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import not_deleted
from app.models.instance import Instance
from app.models.instance_mcp_server import InstanceMcpServer
from app.services.nfs_mount import remote_fs
from app.services.runtime.tool_state_adapter import tool_state_adapter_for
from app.services.tool_permissions import sync_policy_to_engine

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SyncResult:
    """MCP 配置同步结果。"""

    written: bool
    count: int
    message: str
    #: 审批策略有没有跟着重下发。见 sync_mcp_config 的说明。
    policy_pushed: bool = False


async def sync_mcp_config(instance_id: str, db: AsyncSession) -> SyncResult:
    """将 DB 中的活跃 MCP Server 配置同步到引擎配置文件。

    **审批策略跟着一起重下发**（引擎支持的话）：策略里逐 server 的那部分是按
    ``InstanceMcpServer`` 现算的（``tool_permissions.engine_policy_rules``），
    server 变了规则就变了。不跟着同步的话，新加的 server 在引擎侧没有对应的
    ``mcp__<server>`` 规则——而 ``mcp_default = always_ask`` 正是这个特性真正的收益，
    对新 server 失效就等于白做。

    同步失败不抛异常，返回 ``written=False`` 和错误信息。
    """
    result = await db.execute(
        select(Instance).where(Instance.id == instance_id, not_deleted(Instance))
    )
    instance = result.scalar_one_or_none()
    if instance is None:
        return SyncResult(written=False, count=0, message="实例不存在")

    adapter = tool_state_adapter_for(instance.runtime, instance.agent_key)
    servers = await _query_active_mcp_servers(instance_id, db)
    server_dicts = [_to_common_dict(m) for m in servers]

    policy_pushed = False
    try:
        async with remote_fs(instance, db) as fs:
            written = await adapter.write_mcp_servers(fs, server_dicts)
            policy_pushed = await sync_policy_to_engine(db, instance, fs)
    except Exception as e:
        logger.warning(
            "sync_mcp_config: instance=%s 同步失败: %s", instance_id, e,
        )
        return SyncResult(
            written=False, count=len(servers),
            message=f"同步失败: {e}",
        )

    if written:
        msg = f"已同步 {len(servers)} 个 MCP 服务到实例"
    else:
        msg = "引擎不支持 MCP 配置同步"
    return SyncResult(
        written=written, count=len(servers), message=msg,
        policy_pushed=policy_pushed,
    )


async def _query_active_mcp_servers(
    instance_id: str, db: AsyncSession,
) -> list[InstanceMcpServer]:
    """查询实例的活跃 MCP Server 记录（未软删除，不按 is_active 过滤）。

    is_active 过滤由 adapter.write_mcp_servers() 内部处理——
    不活跃的 server 仍传入以便 adapter 清理对应的配置文件。
    """
    result = await db.execute(
        select(InstanceMcpServer).where(
            InstanceMcpServer.instance_id == instance_id,
            not_deleted(InstanceMcpServer),
        )
    )
    return list(result.scalars().all())


def _to_common_dict(mcp: InstanceMcpServer) -> dict:
    """将 InstanceMcpServer 转换为引擎无关的通用 dict。

    args 字段在 DB 中以 dict 存储（模板格式 ``{"argv": [...]}``），
    两个引擎都期望 list 格式，这里统一转换。
    """
    args = mcp.args
    if isinstance(args, dict):
        args = args.get("argv", [])
    elif args is None:
        args = []
    return {
        "name": mcp.name,
        "transport": mcp.transport,
        "command": mcp.command or "",
        "url": mcp.url or "",
        "args": list(args),
        "env": dict(mcp.env or {}),
        "headers": dict(mcp.headers or {}),
        "is_active": mcp.is_active,
    }
