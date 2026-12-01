"""InstanceApiKey — per-instance API keys for external API access.

Keys are stored as SHA-256 hashes; the plaintext is returned only once on
creation. Each instance can have multiple keys for different callers/use cases.
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class InstanceApiKey(BaseModel):
    __tablename__ = "instance_api_keys"
    __table_args__ = (
        # Partial unique index: only one active key can share the same hash.
        Index(
            "uq_instance_api_keys_key_hash_active",
            "key_hash",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    instance_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("instances.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    # Human-readable label, e.g. "ERP Integration" / "CRM Webhook"
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    # Key prefix (first 12 chars), for display in lists, e.g. "staffos-abc123"
    key_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    # SHA-256 hash of the full key. Plaintext is never stored.
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False,
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None,
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, server_default="true", default=True, nullable=False,
    )
