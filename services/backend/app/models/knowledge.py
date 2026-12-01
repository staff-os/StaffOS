"""Knowledge base models — document library with visibility control.

可见性模型（visibility）：
- private:    仅创建者可见
- workspaces: 仅 knowledge_base_workspaces 关联的办公室成员可见
- global:     全局所有用户可见
"""

from enum import Enum

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel

# pgvector 是软依赖：若 pip 未安装（开发环境跳过向量召回时）则 fallback 到 Text
try:
    from pgvector.sqlalchemy import Vector  # type: ignore[import-not-found]
    _VECTOR_AVAILABLE = True
except ImportError:  # pragma: no cover
    Vector = None  # type: ignore[assignment]
    _VECTOR_AVAILABLE = False


class KbVisibility(str, Enum):
    private = "private"
    workspaces = "workspaces"
    global_ = "global"  # 'global' 是 Python 关键字，枚举值仍为 "global"


class KbProvider(str, Enum):
    """知识库提供方：local 为内置 RAG，external 为外部知识库（Dify 规范）。"""

    local = "local"
    external = "external"


class KbDocumentStatus(str, Enum):
    processing = "processing"
    ready = "ready"
    failed = "failed"


class KbIngestPhase(str, Enum):
    """文档入库的细粒度阶段，用于前端展示分块嵌入进度。"""

    pending = "pending"
    extracting = "extracting"
    chunking = "chunking"
    embedding = "embedding"
    done = "done"
    failed = "failed"


class ExternalApiAdapterType(str, Enum):
    """外部知识库 API 适配器类型。

    - external_api: 遵循 Dify 外部知识库 API 规范的通用外部服务（POST {endpoint}/retrieval）
    - dify: 直接对接 Dify 实例的原生知识库 API（POST {base_url}/v1/datasets/{dataset_id}/retrieve）
    """

    external_api = "external_api"
    dify = "dify"


class ExternalKnowledgeApi(BaseModel):
    """外部知识库 API 连接（全局级）。

    adapter_type='external_api' 时遵循 Dify 外部知识库 API 规范，
    endpoint 不含 /retrieval 尾缀，检索时由 external_retrieval 拼接。
    adapter_type='dify' 时直接对接 Dify 实例的原生知识库 API，
    endpoint 为 Dify 实例 base URL（含 /v1），检索时拼接 /datasets/{id}/retrieve。
    api_key 用 AES-256-GCM 加密存储（core.security.encrypt_sensitive）。
    """

    __tablename__ = "external_knowledge_apis"
    __table_args__ = (
        Index(
            "uq_external_knowledge_api_name_active",
            "name",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    endpoint: Mapped[str] = mapped_column(String(512), nullable=False)
    api_key_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    adapter_type: Mapped[str] = mapped_column(
        String(32),
        default=ExternalApiAdapterType.external_api.value,
        server_default="external_api",
        nullable=False,
    )
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False,
    )


class KnowledgeBase(BaseModel):
    __tablename__ = "knowledge_bases"
    __table_args__ = (
        Index(
            "uq_knowledge_base_name_active",
            "name", "created_by",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_knowledge_bases_visibility", "visibility"),
        Index(
            "ix_knowledge_bases_project",
            "project_id",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    # 所属项目（资源隔离边界）。visibility='global' 的知识库跨项目可见。
    project_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="SET NULL"), nullable=True,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    visibility: Mapped[str] = mapped_column(
        String(16), default=KbVisibility.private.value, nullable=False,
    )
    # 提供方：local（内置 RAG）/ external（外部知识库）；创建后不可改
    provider: Mapped[str] = mapped_column(
        String(16), default=KbProvider.local.value,
        server_default="local", nullable=False,
    )
    # 仅 provider='external' 时有值；引用与 external_knowledge_id 创建后不可改
    external_api_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("external_knowledge_apis.id"), nullable=True,
    )
    external_knowledge_id: Mapped[str | None] = mapped_column(
        String(256), nullable=True,
    )
    embedding_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    embedding_dim: Mapped[int | None] = mapped_column(Integer, nullable=True)
    settings: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False,
    )

    documents = relationship(
        "KnowledgeDocument",
        back_populates="kb",
        cascade="all, delete-orphan",
    )
    workspace_links = relationship(
        "KnowledgeBaseWorkspace",
        back_populates="kb",
        cascade="all, delete-orphan",
    )
    agent_links = relationship(
        "KnowledgeBaseAgent",
        back_populates="kb",
        cascade="all, delete-orphan",
    )


class KnowledgeBaseWorkspace(BaseModel):
    """N-to-M between KnowledgeBase and Workspace, used when visibility='workspaces'."""

    __tablename__ = "knowledge_base_workspaces"
    __table_args__ = (
        Index(
            "uq_kb_workspace_active",
            "kb_id", "workspace_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_kb_workspace_kb_id", "kb_id"),
        Index("ix_kb_workspace_workspace_id", "workspace_id"),
    )

    kb_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
        nullable=False,
    )
    workspace_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )

    kb = relationship("KnowledgeBase", back_populates="workspace_links")


class KnowledgeBaseAgent(BaseModel):
    """N-to-M between KnowledgeBase and Instance (AI员工).

    与 visibility 正交：任何可见性的 KB 都可显式关联到某个 AI员工，
    关联即授予该 AI员工读取/检索权限。
    """

    __tablename__ = "knowledge_base_agents"
    __table_args__ = (
        Index(
            "uq_kb_agent_active",
            "kb_id", "instance_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_kb_agent_kb_id", "kb_id"),
        Index("ix_kb_agent_instance_id", "instance_id"),
    )

    kb_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
        nullable=False,
    )
    instance_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("instances.id", ondelete="CASCADE"),
        nullable=False,
    )

    kb = relationship("KnowledgeBase", back_populates="agent_links")


class KnowledgeDocument(BaseModel):
    __tablename__ = "knowledge_documents"
    __table_args__ = (
        Index(
            "uq_knowledge_document_hash_active",
            "kb_id", "content_hash",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_knowledge_documents_kb_id", "kb_id"),
    )

    kb_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_bases.id"), nullable=False,
    )
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    source_uri: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(
        String(16), default=KbDocumentStatus.processing.value, nullable=False,
    )
    # 入库阶段细粒度进度：pending/extracting/chunking/embedding/done/failed
    ingest_phase: Mapped[str] = mapped_column(
        String(16), default=KbIngestPhase.pending.value, nullable=False,
    )
    # 已嵌入 / 总分块数，供前端展示逐块进度条；刷新页面后由此恢复
    processed_chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 文档级分段配置（parse_type/chunk_size/chunk_overlap）；为空时回退 KB 级配置
    settings: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False,
    )

    kb = relationship("KnowledgeBase", back_populates="documents")
    chunks = relationship(
        "KnowledgeChunk",
        back_populates="document",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class KnowledgeChunk(BaseModel):
    """Chunk of extracted text. Lives and dies with parent document via FK CASCADE.
    deleted_at column inherited from BaseModel but unused; always NULL.
    """

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        Index("ix_knowledge_chunks_document_ord", "document_id", "ordinal"),
    )

    document_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 禁用的分段不参与检索召回；用于人工屏蔽低质量片段
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False,
    )
    # 向量召回（M2）：embedding 失败时为 NULL，search 自动 fallback 到 ILIKE。
    # 用不带维度的 vector：维度由各 KB 的 embedding 模型决定，跨 KB 不强制统一。
    if _VECTOR_AVAILABLE:
        embedding: Mapped[list[float] | None] = mapped_column(
            Vector(), nullable=True,
        )
    else:  # pragma: no cover
        embedding: Mapped[str | None] = mapped_column(Text, nullable=True)

    document = relationship("KnowledgeDocument", back_populates="chunks")
