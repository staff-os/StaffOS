"""System Embedding Model -- admin-managed embedding model configs (global).

与 SystemLlmKey（LLM/对话模型）分开管理：embedding 模型有独立的
模型名、Base URL、API Key 与维度，知识库入库/检索时按模型名引用。
"""

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class SystemEmbeddingModel(BaseModel):
    __tablename__ = "system_embedding_models"
    __table_args__ = (
        Index(
            "uq_system_embedding_models_name",
            "name",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    api_key: Mapped[str] = mapped_column(Text, nullable=False)
    dimension: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    skip_ssl_verify: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False,
    )
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False,
    )


OrgEmbeddingModel = SystemEmbeddingModel
