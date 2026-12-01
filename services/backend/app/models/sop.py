"""SOP (Standard Operating Procedure) models.

Stores directed-graph flow definitions (nodes + edges) that get compiled
into SKILL.md instructions by the SOP compiler.
"""

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class Sop(BaseModel):
    """SOP main table — flow metadata and graph anchors."""

    __tablename__ = "sops"
    __table_args__ = (
        Index(
            "uq_sops_slug_org_active",
            "slug",
            "org_id",
            unique=True,
            postgresql_where="deleted_at IS NULL",
        ),
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    slug: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    org_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("organizations.id"), nullable=True
    )
    created_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(16), default="draft", nullable=False
    )  # draft / published / archived
    version: Mapped[str] = mapped_column(
        String(64), default="1.0.0", nullable=False
    )

    # Compiled skill reference — set when SOP is published
    compiled_skill_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("skills.id"), nullable=True
    )

    # SOP metadata (stored as JSON strings)
    trigger_intents: Mapped[str | None] = mapped_column(Text, nullable=True)
    goal: Mapped[str | None] = mapped_column(Text, nullable=True)
    required_info: Mapped[str | None] = mapped_column(Text, nullable=True)
    start_node_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    terminal_node_ids: Mapped[str | None] = mapped_column(Text, nullable=True)


class SopNode(BaseModel):
    """SOP node — a single step in the flow."""

    __tablename__ = "sop_nodes"
    __table_args__ = (
        Index("ix_sop_nodes_sop_id", "sop_id"),
    )

    sop_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sops.id"), nullable=False
    )
    node_id: Mapped[str] = mapped_column(String(64), nullable=False)
    type: Mapped[str] = mapped_column(
        String(32), default="collect_info", nullable=False
    )
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    instruction: Mapped[str | None] = mapped_column(Text, nullable=True)
    optional: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    condition: Mapped[str | None] = mapped_column(Text, nullable=True)
    expected_user_info: Mapped[str | None] = mapped_column(Text, nullable=True)
    allowed_actions: Mapped[str | None] = mapped_column(Text, nullable=True)
    knowledge_scope: Mapped[str | None] = mapped_column(Text, nullable=True)
    retry_policy: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra_metadata: Mapped[str | None] = mapped_column(
        "metadata", Text, nullable=True
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False
    )


class SopEdge(BaseModel):
    """SOP edge — a directed transition between nodes."""

    __tablename__ = "sop_edges"
    __table_args__ = (
        Index("ix_sop_edges_sop_id", "sop_id"),
    )

    sop_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sops.id"), nullable=False
    )
    source_node_id: Mapped[str] = mapped_column(String(64), nullable=False)
    next_node_id: Mapped[str] = mapped_column(String(64), nullable=False)
    condition: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    label: Mapped[str | None] = mapped_column(String(128), nullable=True)
