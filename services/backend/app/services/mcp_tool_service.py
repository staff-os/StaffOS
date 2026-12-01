"""MCP 工具列表与测试服务 — 连接 MCP Server 获取工具列表、调用工具。

使用 mcp Python SDK 的 ClientSession 连接 MCP Server（stdio / sse / http），
支持工具列表获取和工具测试调用。

连接方式映射：
- stdio → stdio_client(StdioServerParameters)
- sse  → sse_client(url, headers)
- http → streamable_http_client(url, headers)  (DB transport "http" 对应 SDK 的 streamable_http)
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack
from typing import Any

from app.models.instance_mcp_server import InstanceMcpServer
from app.schemas.mcp import McpToolInfo, McpToolTestResult

logger = logging.getLogger(__name__)

# 超时常量（秒）
_LIST_TOOLS_TIMEOUT = 15.0
_TEST_TOOL_TIMEOUT = 30.0


async def list_tools(mcp_server: InstanceMcpServer) -> list[McpToolInfo]:
    """连接 MCP Server 并获取工具列表。

    Args:
        mcp_server: InstanceMcpServer 数据库记录

    Returns:
        工具列表，每个工具包含 name, description, input_schema

    Raises:
        RuntimeError: 连接失败或超时
    """
    try:
        return await asyncio.wait_for(
            _do_list_tools(mcp_server),
            timeout=_LIST_TOOLS_TIMEOUT,
        )
    except asyncio.TimeoutError:
        raise RuntimeError(
            f"连接 MCP 服务 '{mcp_server.name}' 超时（{_LIST_TOOLS_TIMEOUT}s），"
            "请检查服务是否正常运行"
        )


async def test_tool(
    mcp_server: InstanceMcpServer,
    tool_name: str,
    arguments: dict,
) -> McpToolTestResult:
    """连接 MCP Server 并调用指定工具。

    Args:
        mcp_server: InstanceMcpServer 数据库记录
        tool_name: 工具名称
        arguments: 工具参数

    Returns:
        测试结果（success, result, error）
    """
    try:
        return await asyncio.wait_for(
            _do_test_tool(mcp_server, tool_name, arguments),
            timeout=_TEST_TOOL_TIMEOUT,
        )
    except asyncio.TimeoutError:
        return McpToolTestResult(
            success=False,
            error=f"工具调用超时（{_TEST_TOOL_TIMEOUT}s），请检查 MCP 服务是否响应正常",
        )


# ---------------------------------------------------------------------------
# 内部实现
# ---------------------------------------------------------------------------

async def _do_list_tools(mcp_server: InstanceMcpServer) -> list[McpToolInfo]:
    """实际执行工具列表获取。"""
    async with AsyncExitStack() as stack:
        session = await _connect(mcp_server, stack)
        result = await session.list_tools()
        tools: list[McpToolInfo] = []
        for tool in result.tools:
            tools.append(McpToolInfo(
                name=tool.name,
                description=tool.description or "",
                input_schema=tool.inputSchema if hasattr(tool, "inputSchema") else (tool.input_schema or {}),
            ))
        return tools


async def _do_test_tool(
    mcp_server: InstanceMcpServer,
    tool_name: str,
    arguments: dict,
) -> McpToolTestResult:
    """实际执行工具调用。"""
    async with AsyncExitStack() as stack:
        session = await _connect(mcp_server, stack)
        result = await session.call_tool(tool_name, arguments)

        # MCP call_tool 返回 CallToolResult，包含 content 列表和 isError 标志
        is_error = getattr(result, "isError", False)
        if is_error:
            error_text = _extract_error_text(result)
            return McpToolTestResult(success=False, error=error_text or "工具调用返回错误")

        # 将结果转为可序列化的 dict
        result_data = _serialize_call_result(result)
        return McpToolTestResult(success=True, result=result_data)


async def _connect(mcp_server: InstanceMcpServer, stack: AsyncExitStack):
    """根据 transport 建立连接并返回初始化后的 ClientSession。

    所有连接资源注册到 stack 中，确保在 stack 退出时正确清理。
    """
    from mcp import ClientSession

    transport = mcp_server.transport
    read_stream: Any
    write_stream: Any

    if transport == "stdio":
        from mcp.client.stdio import StdioServerParameters, stdio_client

        # args 格式转换：DB 中存 dict {"argv": [...]}，SDK 期望 list[str]
        args = mcp_server.args
        if isinstance(args, dict):
            args = args.get("argv", [])
        elif args is None:
            args = []

        params = StdioServerParameters(
            command=mcp_server.command or "",
            args=list(args),
            env=dict(mcp_server.env or {}) if mcp_server.env else None,
        )
        ctx = await stack.enter_async_context(stdio_client(params))
        read_stream, write_stream = ctx[0], ctx[1]

    elif transport == "sse":
        from mcp.client.sse import sse_client

        ctx = await stack.enter_async_context(
            sse_client(
                url=mcp_server.url or "",
                headers=dict(mcp_server.headers or {}) if mcp_server.headers else None,
            )
        )
        read_stream, write_stream = ctx[0], ctx[1]

    elif transport == "http":
        from mcp.client.streamable_http import streamable_http_client

        ctx = await stack.enter_async_context(
            streamable_http_client(
                url=mcp_server.url or "",
                headers=dict(mcp_server.headers or {}) if mcp_server.headers else None,
            )
        )
        # streamable_http_client 返回 (read, write, get_session_id)
        read_stream, write_stream = ctx[0], ctx[1]

    else:
        raise RuntimeError(f"不支持的传输方式: {transport}")

    session = ClientSession(read_stream, write_stream)
    await stack.enter_async_context(session)
    await session.initialize()
    return session


def _extract_error_text(result: Any) -> str:
    """从 CallToolResult 中提取错误文本。"""
    content = getattr(result, "content", None)
    if not content:
        return ""
    texts: list[str] = []
    for item in content:
        text = getattr(item, "text", None)
        if text:
            texts.append(text)
    return "\n".join(texts) if texts else str(result)


def _serialize_call_result(result: Any) -> Any:
    """将 CallToolResult 序列化为可 JSON 化的 dict。"""
    content = getattr(result, "content", None)
    if not content:
        return None

    # 如果只有一个文本结果，直接返回文本
    if len(content) == 1:
        text = getattr(content[0], "text", None)
        if text is not None:
            return text

    # 多个结果项，转为列表
    items: list[Any] = []
    for item in content:
        item_type = getattr(item, "type", None) or type(item).__name__
        text = getattr(item, "text", None)
        if text is not None:
            items.append({"type": item_type, "text": text})
        else:
            # 尝试其他属性
            data: dict[str, Any] = {"type": item_type}
            for attr in ("data", "mimeType", "url", "path", "blob"):
                val = getattr(item, attr, None)
                if val is not None:
                    data[attr] = val
            items.append(data)
    return {"content": items}
