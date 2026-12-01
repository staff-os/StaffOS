"""System Rerank Model -- admin-managed rerank model configs (global).

与 SystemEmbeddingModel 平行：rerank 模型有独立的模型名、Base URL、API Key，
知识库检索时按模型名引用，对混合召回候选做二次重排。
"""

from sqlalchemy import Boolean, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class SystemRerankModel(BaseModel):
    __tablename__ = "system_rerank_models"
    __table_args__ = (
        Index(
            "uq_system_rerank_models_name",
            "name",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    api_key: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    skip_ssl_verify: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False,
    )
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False,
    )


OrgRerankModel = SystemRerankModel
