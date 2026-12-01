"""ProjectDecision — 项目决策记录。

记录项目过程中的关键决策，支持手动添加和从会话中提取。
"""

from sqlalchemy import ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class ProjectDecision(BaseModel):
    __tablename__ = "project_decisions"
    __table_args__ = (
        Index(
            "ix_project_decision_project",
            "project_id",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)

    # 决策者（用户 ID 或实例 ID）
    decided_by: Mapped[str] = mapped_column(String(36), nullable=False)
    decided_by_type: Mapped[str] = mapped_column(
        String(10), default="user", nullable=False,
    )  # user / agent

    # 来源会话（从会话中提取时填写）
    source_session_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("workbench_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_message_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True,
    )

    project = relationship("Project", back_populates="decisions")
