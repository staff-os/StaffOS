// 知识库 API 封装 —— 端点与 staffos-portal/src/stores/knowledge.ts 同源。
// 无本地缓存：各页面自行持有状态，避免与工作台其余部分的 store 语义混用。
import { api, downloadFile } from '@/lib/api'
import { getToken } from '@/lib/auth'
import { consumeSse } from '@/lib/sse'
import type {
  AvailableEmbeddingModel,
  AvailableRerankModel,
  ChunkPreviewResult,
  DifyDatasetInfo,
  DifyDocumentInfo,
  DifyImportResult,
  DocumentParseConfig,
  ExternalApiAdapterType,
  ExternalKnowledgeApiInfo,
  KnowledgeBaseCreatePayload,
  KnowledgeBaseInfo,
  KnowledgeBaseListItem,
  KnowledgeBaseUpdatePayload,
  KnowledgeChunkInfo,
  KnowledgeChunkListResult,
  KnowledgeDocumentListItem,
  KnowledgeSearchResult,
  SearchMethod,
  WorkspaceBrief,
} from './types'

const BASE = '/knowledge-bases'

export interface Pagination {
  page: number
  page_size: number
  total: number
}

// 分页端点的响应体在 envelope 同级带 pagination，lib/api 的类型只声明了 data，
// 运行时字段仍在，这里按需断言取出。
type Paged<T> = { data: T; pagination?: Pagination }

// ── KnowledgeBase CRUD ───────────────────────────────

export async function listKbs(): Promise<KnowledgeBaseListItem[]> {
  const { data } = await api.get<KnowledgeBaseListItem[]>(BASE)
  return data || []
}

export async function getKb(kbId: string): Promise<KnowledgeBaseInfo> {
  const { data } = await api.get<KnowledgeBaseInfo>(`${BASE}/${kbId}`)
  return data
}

export async function createKb(
  payload: KnowledgeBaseCreatePayload,
): Promise<KnowledgeBaseInfo> {
  const { data } = await api.post<KnowledgeBaseInfo>(BASE, payload)
  return data
}

export async function updateKb(
  kbId: string, payload: KnowledgeBaseUpdatePayload,
): Promise<KnowledgeBaseInfo> {
  const { data } = await api.patch<KnowledgeBaseInfo>(`${BASE}/${kbId}`, payload)
  return data
}

export async function deleteKb(kbId: string): Promise<void> {
  await api.delete(`${BASE}/${kbId}`)
}

// ── Documents ────────────────────────────────────────

export async function listDocuments(
  kbId: string, page = 1, pageSize = 50,
): Promise<{ items: KnowledgeDocumentListItem[]; total: number }> {
  const res = (await api.get<KnowledgeDocumentListItem[]>(
    `${BASE}/${kbId}/documents?page=${page}&page_size=${pageSize}`,
  )) as Paged<KnowledgeDocumentListItem[]>
  return { items: res.data || [], total: res.pagination?.total ?? 0 }
}

export async function listExternalDocuments(
  kbId: string, page = 1, pageSize = 50,
): Promise<{ items: DifyDocumentInfo[]; total: number }> {
  const res = (await api.get<DifyDocumentInfo[]>(
    `${BASE}/${kbId}/external-documents?page=${page}&page_size=${pageSize}`,
  )) as Paged<DifyDocumentInfo[]>
  return { items: res.data || [], total: res.pagination?.total ?? 0 }
}

/** 上传文档。用 XHR 而非 fetch，因为需要真实的上传进度百分比。 */
export function uploadDocument(
  kbId: string,
  file: File,
  parseConfig: DocumentParseConfig | null,
  onProgress?: (percent: number) => void,
): Promise<KnowledgeDocumentListItem> {
  const form = new FormData()
  form.append('file', file)
  if (parseConfig) {
    form.append('parse_type', parseConfig.parse_type)
    form.append('chunk_size', String(parseConfig.chunk_size))
    form.append('chunk_overlap', String(parseConfig.chunk_overlap))
  }
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `/api/v1${BASE}/${kbId}/documents`)
    const token = getToken()
    if (token) xhr.setRequestHeader('Authorization', `Bearer ${token}`)
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && onProgress) {
        onProgress(Math.round((e.loaded / e.total) * 100))
      }
    }
    xhr.onload = () => {
      let body: { data?: KnowledgeDocumentListItem; message?: string } = {}
      try {
        body = JSON.parse(xhr.responseText)
      } catch { /* 非 JSON 响应，落到下面的通用报错 */ }
      if (xhr.status >= 200 && xhr.status < 300 && body.data) resolve(body.data)
      else reject(new Error(body.message || `上传失败（HTTP ${xhr.status}）`))
    }
    xhr.onerror = () => reject(new Error('上传失败，请检查网络'))
    xhr.send(form)
  })
}

export async function deleteDocument(kbId: string, docId: string): Promise<void> {
  await api.delete(`${BASE}/${kbId}/documents/${docId}`)
}

export async function retryDocument(kbId: string, docId: string): Promise<void> {
  await api.post(`${BASE}/${kbId}/documents/${docId}/retry`)
}

/** 下载原始文件；文件名取自后端 Content-Disposition，回退到列表里的标题。 */
export async function downloadDocument(
  kbId: string, docId: string, fallbackName: string,
): Promise<void> {
  const { blob, filename } = await downloadFile(
    `${BASE}/${kbId}/documents/${docId}/download`,
  )
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename || fallbackName
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

// ── 分段预览 / 重新分段 ──────────────────────────────

/** 上传向导第 2 步：对尚未入库的文件试切片。 */
export async function previewChunksFromFile(
  kbId: string, file: File, config: DocumentParseConfig,
): Promise<ChunkPreviewResult> {
  const form = new FormData()
  form.append('file', file)
  form.append('parse_type', config.parse_type)
  form.append('chunk_size', String(config.chunk_size))
  form.append('chunk_overlap', String(config.chunk_overlap))
  const { data } = await api.upload<ChunkPreviewResult>(
    `${BASE}/${kbId}/chunk-preview`, form,
  )
  return data
}

export async function previewDocumentChunks(
  kbId: string, docId: string, config: DocumentParseConfig,
): Promise<ChunkPreviewResult> {
  const { data } = await api.post<ChunkPreviewResult>(
    `${BASE}/${kbId}/documents/${docId}/chunk-preview`, config,
  )
  return data
}

export async function rechunkDocument(
  kbId: string, docId: string, config: DocumentParseConfig,
): Promise<void> {
  await api.post(`${BASE}/${kbId}/documents/${docId}/rechunk`, config)
}

// ── Chunks ───────────────────────────────────────────

export async function listChunks(
  kbId: string, docId: string, page = 1, pageSize = 50,
): Promise<KnowledgeChunkListResult> {
  const { data } = await api.get<KnowledgeChunkListResult>(
    `${BASE}/${kbId}/documents/${docId}/chunks?page=${page}&page_size=${pageSize}`,
  )
  return data
}

export async function createChunk(
  kbId: string, docId: string, text: string,
): Promise<KnowledgeChunkInfo> {
  const { data } = await api.post<KnowledgeChunkInfo>(
    `${BASE}/${kbId}/documents/${docId}/chunks`, { text },
  )
  return data
}

export async function updateChunk(
  kbId: string, docId: string, chunkId: string,
  payload: { text?: string; enabled?: boolean },
): Promise<KnowledgeChunkInfo> {
  const { data } = await api.patch<KnowledgeChunkInfo>(
    `${BASE}/${kbId}/documents/${docId}/chunks/${chunkId}`, payload,
  )
  return data
}

export async function deleteChunk(
  kbId: string, docId: string, chunkId: string,
): Promise<void> {
  await api.delete(`${BASE}/${kbId}/documents/${docId}/chunks/${chunkId}`)
}

// ── Search ───────────────────────────────────────────

export interface SearchOptions {
  limit?: number
  similarity_threshold?: number
  vector_weight?: number
  rerank_model?: string | null
  search_method?: SearchMethod
}

export async function searchKb(
  kbId: string, q: string, opts: SearchOptions = {},
): Promise<KnowledgeSearchResult> {
  const params = new URLSearchParams({ q })
  if (opts.limit != null) params.set('limit', String(opts.limit))
  if (opts.similarity_threshold != null) {
    params.set('similarity_threshold', String(opts.similarity_threshold))
  }
  if (opts.vector_weight != null) {
    params.set('vector_weight', String(opts.vector_weight))
  }
  if (opts.rerank_model) params.set('rerank_model', opts.rerank_model)
  if (opts.search_method) params.set('search_method', opts.search_method)
  const { data } = await api.get<KnowledgeSearchResult>(
    `${BASE}/${kbId}/search?${params.toString()}`,
  )
  return data
}

// ── 文档入库进度 SSE ─────────────────────────────────

export interface KbDocumentProgress {
  kb_id: string
  document_id: string
  status?: string
  ingest_phase?: string
  processed_chunks?: number
  total_chunks?: number
  chunk_count?: number
  embedded_chunks?: number
  error_message?: string | null
}

/**
 * 订阅某知识库的文档入库进度。返回一个取消函数。
 * 端点需要 Bearer 鉴权，原生 EventSource 不支持自定义头，故走 fetch + reader。
 */
export function subscribeKbEvents(
  kbId: string,
  onEvent: (ev: KbDocumentProgress) => void,
): () => void {
  const controller = new AbortController()
  const token = getToken()
  void fetch(`/api/v1${BASE}/${kbId}/events`, {
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      Accept: 'text/event-stream',
    },
    signal: controller.signal,
  })
    .then((res) => {
      if (!res.ok || !res.body) return
      return consumeSse<KbDocumentProgress>(res.body, onEvent)
    })
    .catch(() => { /* 断流不打扰用户：列表仍可手动刷新 */ })
  return () => controller.abort()
}

// ── 平台级模型 / 办公室 ──────────────────────────────

export async function listEmbeddingModels(): Promise<AvailableEmbeddingModel[]> {
  const { data } = await api.get<AvailableEmbeddingModel[]>(
    '/embedding-models/available',
  )
  return data || []
}

export async function listRerankModels(): Promise<AvailableRerankModel[]> {
  const { data } = await api.get<AvailableRerankModel[]>(
    '/rerank-models/available',
  )
  return data || []
}

export async function listWorkspaces(): Promise<WorkspaceBrief[]> {
  const { data } = await api.get<WorkspaceBrief[]>('/workspaces')
  return data || []
}

// ── 外部知识库 API 连接 ──────────────────────────────

const EXT_BASE = '/external-knowledge-apis'

export async function listExternalApis(): Promise<ExternalKnowledgeApiInfo[]> {
  const { data } = await api.get<ExternalKnowledgeApiInfo[]>(EXT_BASE)
  return data || []
}

export async function createExternalApi(payload: {
  name: string
  endpoint: string
  api_key: string
  adapter_type: ExternalApiAdapterType
}): Promise<ExternalKnowledgeApiInfo> {
  const { data } = await api.post<ExternalKnowledgeApiInfo>(EXT_BASE, payload)
  return data
}

export async function updateExternalApi(
  apiId: string,
  payload: { name?: string; endpoint?: string; api_key?: string },
): Promise<ExternalKnowledgeApiInfo> {
  const { data } = await api.patch<ExternalKnowledgeApiInfo>(
    `${EXT_BASE}/${apiId}`, payload,
  )
  return data
}

export async function deleteExternalApi(apiId: string): Promise<void> {
  await api.delete(`${EXT_BASE}/${apiId}`)
}

export async function listDifyDatasets(apiId: string): Promise<DifyDatasetInfo[]> {
  const { data } = await api.get<DifyDatasetInfo[]>(`${EXT_BASE}/${apiId}/datasets`)
  return data || []
}

export async function importDifyDatasets(
  apiId: string,
  datasets: { dataset_id: string; name: string; description?: string }[],
): Promise<DifyImportResult> {
  const { data } = await api.post<DifyImportResult>(
    `${EXT_BASE}/${apiId}/import`, { datasets },
  )
  return data
}
