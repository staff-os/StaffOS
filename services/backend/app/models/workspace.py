"""Workspace model — a collaborative space containing multiple Agents."""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class Workspace(BaseModel):
    __tablename__ = "workspaces"

    __table_args__ = (
        Index(
            "uq_workspace_workbench_per_user",
            "created_by",
            unique=True,
            postgresql_where=text("is_workbench = true AND deleted_at IS NULL"),
        ),
        # 办公室列表的取数条件：非工作台、未删、未归档
        Index(
            "ix_workspace_active",
            "archived_at",
            postgresql_where=text("deleted_at IS NULL AND is_workbench = false"),
        ),
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    color: Mapped[str] = mapped_column(String(16), default="#a78bfa", nullable=False)
    icon: Mapped[str] = mapped_column(String(32), default="bot", nullable=False)
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    cluster_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("clusters.id"), nullable=True, index=True,
    )
    project_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("projects.id"), nullable=True, index=True,
    )
    # 群聊负责人（TL）：群聊中未 @ 任何成员时由该智能体回复。指向 instances.id。
    coordinator_instance_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("instances.id", ondelete="SET NULL"), nullable=True,
    )
    decoration_config: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    source_template_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    is_workbench: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    # 临时群聊标记 —— **只剩存量意义**。调度建的群现在建出来就是正式群
    # （见 services/dispatch/orchestrator._create_group），不再打这个标记；
    # 库里还带 true 的是「建群即转正」之前留下的，办公室列表已不再据此过滤。
    is_temporary: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    # 归档时间。归档只是从办公室列表里收起来：数据一条不删，用户仍能从任务会话
    # 点回去看。用它替掉「用户手动保存为群组」——建群不再需要用户表态，代价是
    # 列表会被一次性任务的群撑爆，由 services/dispatch/group_archive 定期收走。
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    # relationships
    cluster = relationship("Cluster", foreign_keys=[cluster_id])
    project = relationship("Project", foreign_keys=[project_id])
    creator = relationship("User", foreign_keys=[created_by])
    blackboard = relationship("Blackboard", back_populates="workspace", uselist=False, cascade="all, delete-orphan")
    members = relationship("WorkspaceMember", back_populates="workspace", cascade="all, delete-orphan")
