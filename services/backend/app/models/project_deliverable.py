"""ProjectDeliverable — 项目交付物。

记录项目产出的文件和文档，从会话产物中聚合或手动添加。
"""

from sqlalchemy import ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class ProjectDeliverable(BaseModel):
    __tablename__ = "project_deliverables"
    __table_args__ = (
        Index(
            "ix_project_deliverable_project",
            "project_id",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False,
    )
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    kind: Mapped[str] = mapped_column(
        String(20), default="note", nullable=False,
    )  # file / note / link

    # 根据 kind 不同，存储不同的内容
    #   file  — storage_key（S3 兼容存储的 key）
    #   note  — content（直接文本内容）
    #   link  — url
    storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    url: Mapped[str | None] = mapped_column(String(2048), nullable=True)

    # 来源会话
    source_session_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("workbench_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )

    project = relationship("Project", back_populates="deliverables")
