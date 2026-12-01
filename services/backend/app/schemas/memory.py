"""Pydantic schemas for the memory system."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class MemoryEntry(BaseModel):
    """A single memory file entry."""

    path: str
    title: str
    content: str = ""
    created_at: datetime | None = None
    source: str = "auto"  # auto / manual / dream


class DigestSummary(BaseModel):
    """Summary of the digest/ directory (QwenPaw ReMe auto_dream output)."""

    summary: str = ""
    interests: list[str] = []
    last_dream_at: datetime | None = None


class MemoryListResponse(BaseModel):
    """Response for listing memory files."""

    instance_id: str
    entries: list[MemoryEntry]
    total: int


class MemoryContentResponse(BaseModel):
    """Response for reading a single memory file."""

    path: str
    content: str
    size: int


class MemoryStatusResponse(BaseModel):
    """Memory system status for an instance."""

    instance_id: str
    entry_count: int
    last_consolidated_at: datetime | None = None
    interests: list[str] = []
    digest_available: bool = False
    proactive_enabled: bool = False
    # 记忆只读：后端所有写路径一律拒绝。给处理不可信输入的员工用。
    memory_read_only: bool = False


class MemoryReadOnlyRequest(BaseModel):
    """Request body for toggling memory read-only."""

    read_only: bool


class MemoryWriteRecordInfo(BaseModel):
    """一次记忆写入的审计行。不含内容本身，只有 sha256。"""

    id: str
    path: str
    action: str
    content_hash: str
    size: int
    actor: str
    source: str
    created_at: datetime | None = None


class MemoryWriteRequest(BaseModel):
    """Request body for writing a memory file."""

    content: str
    title: str = ""


class ConsolidateRequest(BaseModel):
    """发起一次记忆整理。"""

    #: 对这次整理的额外要求。上限与官方 Dreams 的 instructions 一致（4096）。
    instructions: str = ""


class ConsolidationInfo(BaseModel):
    """一次记忆整理作业。

    ``output`` 是**提案**，不是已经生效的记忆——采纳之前源文件一个字没动。
    """

    id: str
    instance_id: str
    status: str
    instructions: str = ""
    actor: str
    source_manifest: list | None = None
    output: str | None = None
    error: str | None = None
    created_at: datetime
    finished_at: datetime | None = None
    adopted_at: datetime | None = None
    adopted_path: str | None = None


class ConsolidationAdoptResponse(BaseModel):
    """采纳一份整理结果后，它落到了哪个记忆文件。"""

    id: str
    adopted_path: str


class ProactiveTriggerResponse(BaseModel):
    """Response from manual proactive trigger."""

    instance_id: str
    success: bool
    message: str = ""
    schedule_id: str | None = None


class ProactiveToggleRequest(BaseModel):
    """Request body for toggling proactive follow-up."""

    enabled: bool
