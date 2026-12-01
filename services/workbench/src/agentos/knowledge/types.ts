// 知识库领域类型 —— 与后端 app/schemas/knowledge.py 对齐，字段命名保持
// snake_case 直传。同源定义见 staffos-portal/src/stores/knowledge.ts。

export type Visibility = 'private' | 'workspaces' | 'global'
export type KbProvider = 'local' | 'external'
export type ExternalApiAdapterType = 'external_api' | 'dify'
export type DocStatus = 'processing' | 'ready' | 'failed'
export type IngestPhase =
  | 'pending' | 'extracting' | 'chunking' | 'embedding' | 'done' | 'failed'
export type ParseType = 'general' | 'naive' | 'qa'
export type SearchMethod = 'vector' | 'full_text' | 'hybrid'

export interface RetrievalConfig {
  search_method: SearchMethod
  top_k: number
  score_threshold_enabled: boolean
  score_threshold: number
  rerank_enabled: boolean
  rerank_model: string | null
  vector_weight: number
}

export function defaultRetrievalConfig(): RetrievalConfig {
  return {
    search_method: 'hybrid',
    top_k: 3,
    score_threshold_enabled: false,
    score_threshold: 0.5,
    rerank_enabled: false,
    rerank_model: null,
    vector_weight: 0.7,
  }
}

export interface KnowledgeBaseListItem {
  id: string
  name: string
  description: string
  visibility: Visibility
  workspace_ids: string[]
  provider: KbProvider
  document_count: number
  created_by: string
  can_write: boolean
  created_at: string
  updated_at: string
}

export interface KnowledgeBaseInfo extends KnowledgeBaseListItem {
  external_api_id: string | null
  external_api_name: string | null
  external_knowledge_id: string | null
  embedding_model: string | null
  embedding_dim: number | null
  parse_type: ParseType
  chunk_size: number
  chunk_overlap: number
  retrieval: RetrievalConfig
}

export interface ExternalKnowledgeApiInfo {
  id: string
  name: string
  endpoint: string
  api_key_masked: string
  adapter_type: ExternalApiAdapterType
  kb_count: number
  created_by: string
  can_write: boolean
  created_at: string
  updated_at: string
}

export interface DifyDatasetInfo {
  id: string
  name: string
  description: string
  document_count: number
  word_count: number
  indexing_technique: string | null
  embedding_model: string | null
  created_at: number | null
}

export interface DifyDocumentInfo {
  id: string
  name: string
  extension: string
  mime_type: string
  size: number
  word_count: number
  display_status: string
  indexing_status: string
  created_at: number | null
}

export interface DifyImportResult {
  imported: KnowledgeBaseInfo[]
  skipped_count: number
}

export interface AvailableEmbeddingModel {
  id: string
  name: string
  model: string
  dimension: number | null
}

export interface AvailableRerankModel {
  id: string
  name: string
  model: string
}

export interface DocumentParseConfig {
  parse_type: ParseType
  chunk_size: number
  chunk_overlap: number
}

export interface ChunkPreviewItem {
  ordinal: number
  text: string
  char_count: number
}

export interface ChunkPreviewResult {
  items: ChunkPreviewItem[]
  total: number
  truncated: boolean
}

export interface KnowledgeDocumentListItem {
  id: string
  kb_id: string
  title: string
  mime_type: string
  size_bytes: number
  status: DocStatus
  ingest_phase: IngestPhase
  processed_chunks: number
  total_chunks: number
  chunk_count: number
  embedded_chunks: number
  error_message: string | null
  parse_type: ParseType
  chunk_size: number
  chunk_overlap: number
  parse_config_overridden: boolean
  created_at: string
}

export interface KnowledgeChunkInfo {
  id: string
  ordinal: number
  text: string
  char_count: number
  has_embedding: boolean
  enabled: boolean
}

export interface KnowledgeChunkListResult {
  document_id: string
  items: KnowledgeChunkInfo[]
  total: number
  page: number
  page_size: number
}

export interface KnowledgeSearchHit {
  document_id: string
  document_title: string
  chunk_id: string
  chunk_ordinal: number
  snippet: string
  content?: string
  score: number
  cosine_sim?: number | null
  keyword_score?: number | null
  keyword_hit?: boolean
  rerank_score?: number | null
  metadata?: Record<string, unknown> | null
}

export interface KnowledgeSearchResult {
  query: string
  hits: KnowledgeSearchHit[]
  mode?: string
  similarity_threshold?: number
  vector_weight?: number
  rerank_model?: string | null
}

export interface KnowledgeBaseCreatePayload {
  name: string
  description?: string
  visibility?: Visibility
  workspace_ids?: string[]
  provider?: KbProvider
  external_api_id?: string | null
  external_knowledge_id?: string | null
  embedding_model?: string | null
  embedding_dim?: number | null
  parse_type?: ParseType
  chunk_size?: number
  chunk_overlap?: number
  retrieval?: RetrievalConfig
}

export interface KnowledgeBaseUpdatePayload {
  name?: string
  description?: string
  visibility?: Visibility
  workspace_ids?: string[]
  embedding_model?: string | null
  embedding_dim?: number | null
  parse_type?: ParseType
  chunk_size?: number
  chunk_overlap?: number
  retrieval?: RetrievalConfig
}

export interface WorkspaceBrief {
  id: string
  name: string
}
