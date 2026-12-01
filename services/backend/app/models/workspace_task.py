"""WorkspaceTask — structured task within a workspace blackboard."""

from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel

FAILURE_TIMEOUT = "timeout"
FAILURE_UNCLAIMED_TIMEOUT = "unclaimed_timeout"
FAILURE_AGENT_REPORTED = "agent_reported"


class WorkspaceTask(BaseModel):
    __tablename__ = "workspace_tasks"

    workspace_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False, index=True)
    priority: Mapped[str] = mapped_column(String(16), default="medium", nullable=False)
    assignee_instance_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("instances.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_by_instance_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("instances.id", ondelete="SET NULL"), nullable=True
    )
    estimated_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    actual_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    token_cost: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_token_cost: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_token_cost: Mapped[int | None] = mapped_column(Integer, nullable=True)
    blocker_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    schedule_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("workspace_schedules.id", ondelete="SET NULL"), nullable=True, index=True
    )
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(String(30), nullable=True)

    # ── 工作台对话内任务跟踪 ──
    # 工作区内展示序号（#1、#2）。创建时取 max(seq)+1，仅用于展示，不做唯一键：
    # 并发下可能撞号，撞了不影响正确性；软删除也不回收号。
    seq: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # 产生该任务的工作台会话。定时任务、黑板页人工创建时为空。
    session_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("workbench_sessions.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    # 创建该任务的 AgentRun，对话内联卡片的锚点。不加外键：run 记录有独立的
    # 保留策略，级联删除会把任务的会话归属一起抹掉。
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    # 验收标准 JSON 文本：[{"text": "...", "done": false}]。本表无其它 JSON 列，
    # 保持 Text + json.loads/dumps 的既有风格。
    acceptance_criteria: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 来源：agent | human | schedule。用于任务面板筛选与埋点。
    origin: Mapped[str] = mapped_column(String(16), default="agent", nullable=False)

    workspace = relationship("Workspace", foreign_keys=[workspace_id])
    assignee = relationship("Instance", foreign_keys=[assignee_instance_id])
    schedule = relationship("WorkspaceSchedule", foreign_keys=[schedule_id])
