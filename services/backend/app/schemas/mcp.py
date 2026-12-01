"""Pydantic schemas for MCP Server management."""

import typing
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

# 平台规范的传输方式，引擎方言由 ToolStateAdapter 负责转换
McpTransport = Literal["stdio", "sse", "http"]


class McpServerCreate(BaseModel):
    name: str
    transport: McpTransport
    command: str | None = None
    url: str | None = None
    args: dict | None = None
    env: dict | None = None
    headers: dict | None = None


class McpServerUpdate(BaseModel):
    name: str | None = None
    transport: McpTransport | None = None
    command: str | None = None
    url: str | None = None
    args: dict | None = None
    env: dict | None = None
    headers: dict | None = None
    is_active: bool | None = None


class McpServerInfo(BaseModel):
    id: str
    instance_id: str
    name: str
    transport: str
    command: str | None
    url: str | None
    args: dict | None
    env: dict | None
    headers: dict | None
    is_active: bool
    source: str
    source_gene_id: str | None
    created_at: datetime


class McpToolInfo(BaseModel):
    """MCP Server 提供的单个工具信息。"""
    name: str
    description: str
    input_schema: dict


class McpToolTestRequest(BaseModel):
    """工具测试请求体。"""
    arguments: dict = {}


class McpToolTestResult(BaseModel):
    """工具测试结果。"""
    success: bool
    result: typing.Any | None = None
    error: str | None = None
