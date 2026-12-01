"""技能元数据及实例安装记录。"""

from enum import Enum

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class ContentVisibility(str, Enum):
    public = "public"
    org_private = "org_private"


class SkillSource(str, Enum):
    official = "official"
    clawhub = "clawhub"
    community = "community"
    agent = "agent"
    manual = "manual"
    sop = "sop"


class SkillReviewStatus(str, Enum):
    pending_owner = "pending_owner"
    pending_admin = "pending_admin"
    approved = "approved"
    rejected = "rejected"


class InstanceSkillStatus(str, Enum):
    installing = "installing"
    learning = "learning"
    installed = "installed"
    learn_failed = "learn_failed"
    failed = "failed"
    uninstalling = "uninstalling"
    forgetting = "forgetting"
    forget_failed = "forget_failed"
    simplified = "simplified"


class Skill(BaseModel):
    __tablename__ = "skills"
    __table_args__ = (
        Index(
            "uq_skills_slug_version_active",
            "slug",
            "version",
            unique=True,
            postgresql_where="deleted_at IS NULL",
        ),
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    slug: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    short_description: Mapped[str | None] = mapped_column(String(256), nullable=True)
    category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    tags: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array
    source: Mapped[str] = mapped_column(
        String(16), default=SkillSource.official, nullable=False
    )
    source_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    icon: Mapped[str | None] = mapped_column(String(32), nullable=True)
    version: Mapped[str] = mapped_column(String(64), default="1.0.0", nullable=False)
    manifest: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON
    dependencies: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array
    synergies: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array

    parent_skill_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("skills.id"), nullable=True
    )
    created_by_instance_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("instances.id"), nullable=True
    )

    install_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    avg_rating: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    is_featured: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    review_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    is_published: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    synced_at: Mapped[DateTime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    source_registry: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )

    created_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=True
    )
    visibility: Mapped[str] = mapped_column(
        String(16), default=ContentVisibility.public, nullable=False,
        server_default="public",
    )


class InstanceSkill(BaseModel):
    __tablename__ = "instance_skills"
    __table_args__ = (
        Index(
            "uq_instance_skill_active",
            "instance_id",
            "skill_id",
            unique=True,
            postgresql_where="deleted_at IS NULL",
        ),
    )

    instance_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("instances.id"), nullable=False, index=True
    )
    skill_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("skills.id"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(
        String(20), default=InstanceSkillStatus.installing, nullable=False
    )
    installed_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    learning_output: Mapped[str | None] = mapped_column(Text, nullable=True)
    config_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON
    usage_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    installed_at: Mapped[str | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
