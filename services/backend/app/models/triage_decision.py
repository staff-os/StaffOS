"""TriageDecision — 一次「用户目标 → 由谁来做」的分诊决策留痕。

与 DecisionRecord 的区别：后者是智能体在某个办公室内做出的决策
（workspace_id / agent_instance_id 均非空），而分诊发生在办公室之前
（group 决策会新建办公室），主体是用户与平台，故独立建模。

留痕用途：决策可回溯与调参、同一目标的幂等复用（避免重复建办公室）。
"""

from enum import Enum

from sqlalchemy import Boolean, Float, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class TriageDecisionType(str, Enum):
    single = "single"      # 单个智能体可解决，直接绑定开聊
    group = "group"        # 需多个智能体协作，建群
    ask = "ask"            # 置信度不足或决策不可用，交回用户手选


class TriageStatus(str, Enum):
    pending = "pending"        # 已决策，等待用户确认
    confirmed = "confirmed"    # 用户已确认，正在执行
    rejected = "rejected"      # 用户否决
    done = "done"              # 已落地（会话或办公室已就绪）
    failed = "failed"          # 执行失败


class TriageDecision(BaseModel):
    __tablename__ = "triage_decisions"
    __table_args__ = (
        Index(
            "ix_triage_decision_user_hash",
            "user_id",
            "objective_hash",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True,
    )

    objective: Mapped[str] = mapped_column(Text, nullable=False)
    objective_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    # 召回的候选与最终选定的成员（instance_id 列表）
    candidate_ids: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=list)
    chosen_ids: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=list)
    coordinator_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # False 表示本次决策未用上 LLM（降级为关键词匹配）
    llm_used: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False,
    )

    status: Mapped[str] = mapped_column(
        String(16), default=TriageStatus.pending, nullable=False,
    )
    result_session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    result_workspace_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
