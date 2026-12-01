"""Pydantic schemas for the knowledge base module."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

Visibility = Literal["private", "workspaces", "global"]
# 知识库提供方：local 内置 RAG / external 外部知识库（Dify 规范）
KbProvider = Literal["local", "external"]
# 外部知识库 API 适配器类型：external_api 通用外部知识库 API / dify 直接对接 Dify 实例
ExternalApiAdapterType = Literal["external_api", "dify"]
DocStatus = Literal["processing", "ready", "failed"]
ParseType = Literal["general", "naive", "qa"]
# 检索方式：向量 / 全文（关键词）/ 混合
SearchMethod = Literal["vector", "full_text", "hybrid"]

CHUNK_SIZE_DEFAULT = 500
CHUNK_SIZE_MIN = 50
CHUNK_SIZE_MAX = 4000
TOP_K_DEFAULT = 3
TOP_K_MIN = 1
TOP_K_MAX = 50
IngestPhase = Literal[
    "pending", "extracting", "chunking", "embedding", "done", "failed",
]


# ── Retrieval ──────────────────────────────────────────────

class RetrievalConfig(BaseModel):
    """知识库检索设置；持久化在 KnowledgeBase.settings['retrieval']。"""

    search_method: SearchMethod = "hybrid"
    top_k: int = Field(default=TOP_K_DEFAULT, ge=TOP_K_MIN, le=TOP_K_MAX)
    score_threshold_enabled: bool = False
    score_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    rerank_enabled: bool = False
    rerank_model: str | None = Field(default=None, max_length=128)
    # 混合检索时向量分量权重 [0,1]，关键词权重为 1-vector_weight
    vector_weight: float = Field(default=0.7, ge=0.0, le=1.0)

    @classmethod
    def from_settings(cls, settings: dict | None) -> RetrievalConfig:
        """从 KB 的 settings JSONB 解析检索配置，缺省或非法时回退默认值。"""
        raw = (settings or {}).get("retrieval")
        if not isinstance(raw, dict):
            return cls()
        try:
            return cls.model_validate(raw)
        except ValidationError:
            return cls()


# ── ExternalKnowledgeApi ───────────────────────────────────

class ExternalKnowledgeApiCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    # external_api: 不含 /retrieval 尾缀；dify: Dify 实例 base URL（含 /v1）
    # service 层校验 http(s):// 前缀并 strip 尾部 /
    endpoint: str = Field(min_length=1, max_length=512)
    api_key: str = Field(min_length=1, max_length=512)
    adapter_type: ExternalApiAdapterType = "external_api"


class ExternalKnowledgeApiUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    endpoint: str | None = Field(default=None, min_length=1, max_length=512)
    # None 或空串 = 保留原 key；非空 = 替换
    api_key: str | None = Field(default=None, max_length=512)
    # 适配器类型创建后不可改（两种类型的 endpoint 语义不同，切换易混乱）
    adapter_type: ExternalApiAdapterType | None = None


class ExternalKnowledgeApiInfo(BaseModel):
    id: str
    name: str
    endpoint: str
    # 脱敏后的 key，明文不出库
    api_key_masked: str
    adapter_type: ExternalApiAdapterType = "external_api"
    # 被多少个未删除的外部知识库引用（引用中不可删除）
    kb_count: int = 0
    created_by: str
    can_write: bool = False
    created_at: datetime
    updated_at: datetime


class DifyDatasetInfo(BaseModel):
    """Dify 实例上的知识库列表项，用于前端选择 external_knowledge_id。"""

    id: str
    name: str
    description: str = ""
    document_count: int = 0
    word_count: int = 0
    indexing_technique: str | None = None
    embedding_model: str | None = None
    created_at: int | None = None


class DifyDocumentInfo(BaseModel):
    """Dify 实例上的文档列表项，用于外部知识库只读展示。"""

    id: str
    name: str
    extension: str = ""
    mime_type: str = ""
    size: int = 0
    word_count: int = 0
    display_status: str = ""
    indexing_status: str = ""
    created_at: int | None = None


class DifyDatasetImportItem(BaseModel):
    """单个 Dify 数据集导入项。"""

    dataset_id: str = Field(min_length=1, max_length=256)
    name: str = Field(min_length=1, max_length=128)
    description: str = ""


class DifyDatasetImportRequest(BaseModel):
    """从 Dify 批量导入知识库的请求体。"""

    datasets: list[DifyDatasetImportItem] = Field(min_length=1)


# ── KnowledgeBase ──────────────────────────────────────────

class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = ""
    visibility: Visibility = "private"
    # 仅当 visibility='workspaces' 时使用；其它模式忽略
    workspace_ids: list[str] = Field(default_factory=list)
    # 提供方；external 时必须提供 external_api_id + external_knowledge_id，
    # 且 embedding / 分段配置不生效。创建后不可改。
    provider: KbProvider = "local"
    external_api_id: str | None = None
    external_knowledge_id: str | None = Field(default=None, max_length=256)
    # embedding 模型配置；为空则入库时用后端默认模型。可在设置页切换。
    embedding_model: str | None = Field(default=None, max_length=64)
    embedding_dim: int | None = Field(default=None, gt=0, le=65536)
    # 分段策略：general/naive/qa；chunk_size 为单块最大字符数，overlap 为相邻块重叠
    parse_type: ParseType = "general"
    chunk_size: int = Field(default=CHUNK_SIZE_DEFAULT, ge=CHUNK_SIZE_MIN, le=CHUNK_SIZE_MAX)
    chunk_overlap: int = Field(default=0, ge=0, le=CHUNK_SIZE_MAX // 2)
    # 检索设置；缺省时用默认（混合检索）。可在设置页修改。
    retrieval: RetrievalConfig = Field(default_factory=RetrievalConfig)


class KnowledgeBaseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = None
    visibility: Visibility | None = None
    # 显式传 None 表示不改动；传 [] 表示清空（仅 workspaces 模式有意义）
    workspace_ids: list[str] | None = None
    # embedding 模型切换：字段是否出现在 model_fields_set 中区分"未改动"与"显式置空"。
    # 置空表示回退到内置默认模型。切换会触发知识库全部文档重新嵌入。
    embedding_model: str | None = Field(default=None, max_length=64)
    embedding_dim: int | None = Field(default=None, gt=0, le=65536)
    parse_type: ParseType | None = None
    chunk_size: int | None = Field(default=None, ge=CHUNK_SIZE_MIN, le=CHUNK_SIZE_MAX)
    chunk_overlap: int | None = Field(default=None, ge=0, le=CHUNK_SIZE_MAX // 2)
    # 检索设置变更不触发文档重嵌；None 表示不改动
    retrieval: RetrievalConfig | None = None


class KnowledgeBaseInfo(BaseModel):
    id: str
    name: str
    description: str
    visibility: Visibility
    workspace_ids: list[str] = []
    provider: KbProvider = "local"
    external_api_id: str | None = None
    # 外部 API 连接名称，设置页展示用
    external_api_name: str | None = None
    external_knowledge_id: str | None = None
    embedding_model: str | None = None
    embedding_dim: int | None = None
    parse_type: ParseType = "general"
    chunk_size: int = CHUNK_SIZE_DEFAULT
    chunk_overlap: int = 0
    retrieval: RetrievalConfig = Field(default_factory=RetrievalConfig)
    document_count: int = 0
    created_by: str
    can_write: bool = False
    created_at: datetime
    updated_at: datetime


class KnowledgeBaseListItem(BaseModel):
    id: str
    name: str
    description: str
    visibility: Visibility
    workspace_ids: list[str] = []
    provider: KbProvider = "local"
    document_count: int = 0
    created_by: str
    can_write: bool = False
    created_at: datetime
    updated_at: datetime


# ── KnowledgeDocument ──────────────────────────────────────

class KnowledgeDocumentInfo(BaseModel):
    id: str
    kb_id: str
    title: str
    mime_type: str
    size_bytes: int
    status: DocStatus
    ingest_phase: IngestPhase = "pending"
    processed_chunks: int = 0
    total_chunks: int = 0
    error_message: str | None = None
    chunk_count: int = 0
    # 已生成 embedding 的分块数；< chunk_count 表示嵌入未完成
    embedded_chunks: int = 0
    # 生效中的分段配置（文档级覆盖优先，否则为知识库默认）
    parse_type: ParseType = "general"
    chunk_size: int = CHUNK_SIZE_DEFAULT
    chunk_overlap: int = 0
    # True 表示该文档有独立分段配置；False 表示沿用知识库默认
    parse_config_overridden: bool = False
    created_by: str
    created_at: datetime
    updated_at: datetime


class KnowledgeDocumentListItem(BaseModel):
    id: str
    kb_id: str
    title: str
    mime_type: str
    size_bytes: int
    status: DocStatus
    ingest_phase: IngestPhase = "pending"
    processed_chunks: int = 0
    total_chunks: int = 0
    chunk_count: int = 0
    embedded_chunks: int = 0
    error_message: str | None = None
    parse_type: ParseType = "general"
    chunk_size: int = CHUNK_SIZE_DEFAULT
    chunk_overlap: int = 0
    parse_config_overridden: bool = False
    created_at: datetime


# ── KnowledgeChunk ─────────────────────────────────────────

class KnowledgeChunkInfo(BaseModel):
    id: str
    ordinal: int
    text: str
    char_count: int
    has_embedding: bool = False
    enabled: bool = True


class KnowledgeChunkCreate(BaseModel):
    text: str = Field(min_length=1, max_length=CHUNK_SIZE_MAX)


class KnowledgeChunkUpdate(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=CHUNK_SIZE_MAX)
    enabled: bool | None = None


class KnowledgeChunkListResult(BaseModel):
    document_id: str
    items: list[KnowledgeChunkInfo] = []
    total: int = 0
    page: int = 1
    page_size: int = 50


# ── Chunk preview / re-chunk ───────────────────────────────

class DocumentParseConfig(BaseModel):
    """文档级分段配置，用于分段预览与重新切分。"""

    parse_type: ParseType = "general"
    chunk_size: int = Field(default=CHUNK_SIZE_DEFAULT, ge=CHUNK_SIZE_MIN, le=CHUNK_SIZE_MAX)
    chunk_overlap: int = Field(default=0, ge=0, le=CHUNK_SIZE_MAX // 2)


class ChunkPreviewItem(BaseModel):
    ordinal: int
    text: str
    char_count: int


class ChunkPreviewResult(BaseModel):
    items: list[ChunkPreviewItem] = []
    total: int = 0
    # True 表示分块总数超过返回上限，items 已被截断
    truncated: bool = False


# ── Search ─────────────────────────────────────────────────

class KnowledgeSearchHit(BaseModel):
    document_id: str
    document_title: str
    chunk_id: str
    chunk_ordinal: int
    # snippet 为命中高亮片段（前端展示用，会被截断）；content 为完整分块正文
    # （供 agent 消费，避免只拿到 160 字截断内容）
    snippet: str
    content: str = ""
    score: float
    # 仅在向量召回链路命中时填，纯 ILIKE 路径为 None
    cosine_sim: float | None = None
    # 关键词相似度分量 [0,1]；向量链路与 ILIKE 链路都会填
    keyword_score: float | None = None
    keyword_hit: bool = False
    # rerank 模型二次打分；未启用 rerank 时为 None
    rerank_score: float | None = None
    # 外部知识库 records.metadata 透传；本地检索路径恒为 None
    metadata: dict | None = None


class KnowledgeSearchResult(BaseModel):
    query: str
    hits: list[KnowledgeSearchHit] = []
    # "vector" / "ilike" / "hybrid" / "external"，便于前端 / agent 知道走的是哪条路径
    mode: str = "ilike"
    # 回显本次检索使用的参数，供检索测试页展示
    similarity_threshold: float = 0.0
    vector_weight: float = 0.7
    # 本次检索实际生效的 rerank 模型名；未启用时为 None
    rerank_model: str | None = None
