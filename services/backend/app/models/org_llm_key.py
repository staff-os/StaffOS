"""System LLM Key -- admin-managed API keys for LLM providers (global, no org isolation)."""

from sqlalchemy import JSON, BigInteger, Boolean, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class SystemLlmKey(BaseModel):
    __tablename__ = "system_llm_keys"
    __table_args__ = (
        Index(
            "uq_system_llm_keys_provider",
            "provider",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        # 全局至多一条默认。唯一键就是这个布尔列本身 —— 谓词把范围限定在值为
        # true 的活行上，于是最多只能有一行。索引必须至少有一个键，不给列会生成
        # `ON t () WHERE ...` 这种非法 SQL。
        Index(
            "uq_system_llm_keys_default",
            "is_default",
            unique=True,
            postgresql_where=text("is_default = true AND deleted_at IS NULL"),
        ),
    )

    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str | None] = mapped_column(String(128), nullable=True)
    api_key: Mapped[str] = mapped_column(Text, nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    api_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    system_token_limit: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    skip_ssl_verify: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    allowed_models: Mapped[list | None] = mapped_column(JSON, nullable=True, default=None)
    is_default: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    default_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False
    )


OrgLlmKey = SystemLlmKey
OrgModelProvider = SystemLlmKey
