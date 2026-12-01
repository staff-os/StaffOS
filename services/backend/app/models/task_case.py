"""TaskCase — 任务执行结果归档为可复用的案例。

当一次调度任务完成后，用户可以将执行结果归档为案例，供后续类似任务参考。
案例库是全局共享的知识资产，人和 AI 都可以检索和复用。
"""

from sqlalchemy import ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class TaskCase(BaseModel):
    __tablename__ = "task_cases"
    __table_args__ = (
        Index(
            "ix_task_case_status",
            "status",
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_task_case_tags",
            "tags",
            postgresql_using="gin",
        ),
    )

    title: Mapped[str] = mapped_column(String(256), nullable=False)
    # 原始任务目标
    objective: Mapped[str] = mapped_column(Text, nullable=False)
    # 执行摘要（从 dispatch_run.summary 提取或手动填写）
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # 结构化执行步骤和结果（从 dispatch_run.actions 提取）
    steps: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=list)
    # 关键经验/教训
    lessons: Mapped[str] = mapped_column(Text, default="", nullable=False)

    # 标签（用于检索和分类）
    tags: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=list)

    # 归档来源
    dispatch_run_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("dispatch_runs.id", ondelete="SET NULL"),
        nullable=True,
    )
    archived_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False,
    )

    # 可选关联项目
    project_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
    )

    # 状态: draft / published / deprecated
    status: Mapped[str] = mapped_column(
        String(20), default="published", nullable=False,
    )

    # 引用次数（被 AI 或人检索引用时 +1）
    reference_count: Mapped[int] = mapped_column(
        default=0, nullable=False,
    )

    # relationships
    project = relationship("Project", foreign_keys=[project_id])
