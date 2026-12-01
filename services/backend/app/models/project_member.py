"""ProjectMember — 项目成员与角色。

项目是组织内资源隔离边界：只有项目成员可访问项目及其私域资源。
角色: owner / admin / member / viewer；owner_id 为空时 Project.created_by 视为 owner。
"""

from sqlalchemy import ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class ProjectMember(BaseModel):
    __tablename__ = "project_members"
    __table_args__ = (
        Index(
            "uq_project_member",
            "project_id",
            "user_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_project_member_user",
            "user_id",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False,
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    # owner / admin / member / viewer
    role: Mapped[str] = mapped_column(String(16), default="member", nullable=False)

    project = relationship("Project", back_populates="members")
