"""AI Employee Template model."""

from enum import Enum

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel
from app.models.skill import ContentVisibility


class TemplateItemType(str, Enum):
    skill = "skill"
    genome = "genome"


class InstanceTemplate(BaseModel):
    __tablename__ = "instance_templates"
    __table_args__ = (
        Index(
            "uq_instance_templates_slug_active",
            "slug",
            unique=True,
            postgresql_where="deleted_at IS NULL",
        ),
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    slug: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    short_description: Mapped[str | None] = mapped_column(String(256), nullable=True)
    icon: Mapped[str | None] = mapped_column(String(32), nullable=True)
    skill_slugs: Mapped[str | None] = mapped_column(Text, nullable=True)  # deprecated, use template_items

    source_instance_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("instances.id"), nullable=True
    )

    # AgentTemplate Spec v1 全文（app/schemas/agent_template_spec.py）。
    # 为空表示旧版模板，仅有 template_items 里的技能引用。
    spec: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    spec_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False,
    )
    version: Mapped[str] = mapped_column(
        String(32), default="1.0.0", server_default="1.0.0", nullable=False,
    )
    category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    tags: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # platform=平台内置（seed 下发，组织只读）；org=组织模板；user=个人草稿
    author: Mapped[str] = mapped_column(
        String(16), default="user", server_default="user", nullable=False,
    )
    maturity: Mapped[str] = mapped_column(
        String(16), default="stable", server_default="stable", nullable=False,
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False,
    )

    is_published: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_featured: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    use_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=True
    )
    visibility: Mapped[str] = mapped_column(
        String(16), default=ContentVisibility.public, nullable=False,
        server_default="public",
    )


class TemplateItem(BaseModel):
    __tablename__ = "template_items"
    __table_args__ = (
        Index(
            "uq_template_item_active",
            "template_id",
            "item_type",
            "item_slug",
            unique=True,
            postgresql_where="deleted_at IS NULL",
        ),
    )

    template_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("instance_templates.id"),
        nullable=False, index=True,
    )
    item_type: Mapped[str] = mapped_column(String(16), nullable=False)
    item_slug: Mapped[str] = mapped_column(String(128), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
