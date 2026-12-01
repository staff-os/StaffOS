"""Project — resource isolation boundary (workspace).

智能体、知识库、会话、案例都单归属于某个 Project，切换项目即整体切换
可见资源。没有隔离需求的用户对项目概念无感。

与 Workspace（群聊协作空间）正交：一个 Project 可以可选地关联一个 Workspace。
"""

from sqlalchemy import Boolean, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class Project(BaseModel):
    __tablename__ = "projects"
    __table_args__ = (
        Index(
            "ix_project_status",
            "status",
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_project_owner",
            "owner_id",
            postgresql_where=text("deleted_at IS NULL"),
        ),
        # 全站只允许一个默认项目。原索引按 org_id 分组，去掉组织维度后改判 is_default
        # 本身：谓词已把范围收敛到 true，于是活行最多只能有一条。
        Index(
            "uq_project_default",
            "is_default",
            unique=True,
            postgresql_where=text("is_default = true AND deleted_at IS NULL"),
        ),
    )

    title: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    objective: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="active", nullable=False,
    )  # active / completed / archived

    # 默认项目：不写 ProjectMember，对所有登录用户可见，不可删除、不可归档
    is_default: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), default=False, nullable=False,
    )

    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False,
    )
    owner_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=True,
    )

    # 可选关联群聊协作空间
    workspace_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True,
    )

    # relationships
    decisions = relationship(
        "ProjectDecision", back_populates="project",
        cascade="all, delete-orphan",
    )
    deliverables = relationship(
        "ProjectDeliverable", back_populates="project",
        cascade="all, delete-orphan",
    )
    members = relationship(
        "ProjectMember", back_populates="project",
        cascade="all, delete-orphan",
    )
