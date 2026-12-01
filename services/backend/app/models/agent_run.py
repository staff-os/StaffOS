"""AgentRun — one execution of an agent for a single user turn."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.agent_run_event import AgentRunEvent


class AgentRun(Base):
    __tablename__ = "agent_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True,
                                    default=lambda: str(uuid.uuid4()))
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workbench_sessions.id"), nullable=False, index=True,
    )
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    instance_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    # run 树。统一工作入口的一个用户回合会展开成多个 Agent 的执行，前端要能把它们
    # 归到同一次编排下，而不是平铺成互不相关的 run。
    #   parent_run_id   — 直接上级 run（委派链），顶层 run 为空
    #   dispatch_run_id — 所属的 DispatchRun（顶层与全部子 run 都指向同一条），
    #                     普通单聊为空
    parent_run_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("agent_runs.id", name="fk_agent_runs_parent_run_id"),
        nullable=True, index=True,
    )
    dispatch_run_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True,
    )

    goal: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 这一轮是谁发起的。见 app.schemas.agent_event.RunTrigger。
    #
    # 过去「一次用户消息一个 run」是隐含前提，于是定时任务、编排、以及引擎自己
    # 开的那种轮次在库里与用户提问长得一模一样，审计时分不出来。存量行由迁移
    # 回填成 user。前端还要靠它给自发汇报打标识（见 background_report）。
    trigger: Mapped[str] = mapped_column(String(24), nullable=False, default="user")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    # 跑完了「为什么停」。见 app.schemas.agent_event.StopReason。只在 status
    # 落到 completed 时写：失败与中断的原因由 status 自己说清楚了。存量 run 为
    # 空，读取方按 end_turn 处理。
    stop_reason: Mapped[str | None] = mapped_column(String(24), nullable=True)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)

    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False,
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_event_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    usage_input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    usage_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    usage_cached_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    events: Mapped[list[AgentRunEvent]] = relationship(
        back_populates="run",
        order_by="AgentRunEvent.event_id",
    )

    __table_args__ = (
        Index("idx_agent_runs_session_active", "session_id",
              postgresql_where="deleted_at IS NULL"),
    )
