"""System required skill -- skills that must be installed when an agent joins a workspace (global)."""

from sqlalchemy import ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class SystemRequiredSkill(BaseModel):
    __tablename__ = "system_required_skills"

    skill_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("skills.id"), nullable=False
    )

    __table_args__ = (
        Index(
            "uq_system_required_skill_active",
            "skill_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )


OrgRequiredSkill = SystemRequiredSkill
