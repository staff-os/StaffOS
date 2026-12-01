"""AgentCapabilityProfile — 智能体能力画像，供分诊匹配与消息路由语义打分使用。

一个 AI 员工一行，聚合其人设、已装技能、关联知识库、MCP 能力为一段可检索的
自述文本 + 向量。输入变化时先打 ``stale`` 标记，由分诊链路懒重算，避免装技能等
热路径被 LLM/embedding 调用拖慢。

embedding 用平台内置本地模型生成（维度稳定、零配置），与知识库各自的 embedding
模型无关，因此与 KnowledgeChunk 一样使用不带维度的 vector 列。
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel

# pgvector 是软依赖：若 pip 未安装（开发环境跳过向量召回时）则 fallback 到 Text
try:
    from pgvector.sqlalchemy import Vector  # type: ignore[import-not-found]
    _VECTOR_AVAILABLE = True
except ImportError:  # pragma: no cover
    Vector = None  # type: ignore[assignment]
    _VECTOR_AVAILABLE = False


class AgentCapabilityProfile(BaseModel):
    __tablename__ = "agent_capability_profiles"
    __table_args__ = (
        Index(
            "uq_agent_capability_profile_instance",
            "instance_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_agent_capability_profile_stale",
            "stale",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    instance_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("instances.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # 能力自述：优先 LLM 生成，失败时用模板拼接降级
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # 结构化关键词，用于无向量时的回退匹配与结果解释
    keywords: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=list)
    # 画像输入的指纹：未变化则跳过重算
    source_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    # 输入已变化、等待重算
    stale: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False,
    )
    refreshed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None,
    )

    # embedding 生成失败时为 NULL，匹配自动 fallback 到关键词
    if _VECTOR_AVAILABLE:
        embedding: Mapped[list[float] | None] = mapped_column(
            Vector(), nullable=True,
        )
    else:  # pragma: no cover
        embedding: Mapped[str | None] = mapped_column(Text, nullable=True)
