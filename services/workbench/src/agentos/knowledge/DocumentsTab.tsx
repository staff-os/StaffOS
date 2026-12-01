// DocumentsTab.tsx — 文档列表：入库状态与进度（SSE 实时刷新）、上传、下载、
// 重新嵌入、删除，以及分段（chunk）查看/编辑/新增/删除与文档级重新分段。
import { useCallback, useEffect, useRef, useState } from 'react'
import { Icon } from '../icons'
import { Badge, Btn, Modal } from '../primitives'
import * as kbApi from './api'
import { ChunkConfig } from './ChunkConfig'
import { EmptyState, ErrorBar, Hint, TextArea, errMsg } from './controls'
import { UploadModal } from './UploadModal'
import type {
  ChunkPreviewResult,
  DocStatus,
  DocumentParseConfig,
  KnowledgeBaseInfo,
  KnowledgeChunkInfo,
  KnowledgeDocumentListItem,
} from './types'

const CHUNKS_PAGE_SIZE = 50

const STATUS_LABEL: Record<DocStatus, string> = {
  processing: '处理中',
  ready: '就绪',
  failed: '失败',
}

const PHASE_LABEL: Record<string, string> = {
  pending: '排队中',
  extracting: '提取文本',
  chunking: '分段',
  embedding: '向量化',
  done: '完成',
  failed: '失败',
}

export function DocumentsTab({ kb }: { kb: KnowledgeBaseInfo }) {
  const [docs, setDocs] = useState<KnowledgeDocumentListItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [uploadOpen, setUploadOpen] = useState(false)
  const [chunksDoc, setChunksDoc] = useState<KnowledgeDocumentListItem | null>(null)
  const [rechunkDoc, setRechunkDoc] = useState<KnowledgeDocumentListItem | null>(null)
  const [confirmDelete, setConfirmDelete] = useState<KnowledgeDocumentListItem | null>(null)
  const [note, setNote] = useState('')
  // 列表在 SSE 回调里按 id 增量更新，用 ref 保证回调读到最新快照
  const docsRef = useRef<KnowledgeDocumentListItem[]>([])
  docsRef.current = docs

  const reload = useCallback(() => {
    setError('')
    kbApi
      .listDocuments(kb.id, 1, 100)
      .then(({ items }) => { setDocs(items); setLoading(false) })
      .catch((e) => { setError(errMsg(e, '加载文档失败')); setLoading(false) })
  }, [kb.id])

  useEffect(() => {
    setLoading(true)
    reload()
  }, [reload])

  // 入库进度：processing → ready/failed 的状态迁移不靠轮询
  useEffect(() => {
    const stop = kbApi.subscribeKbEvents(kb.id, (ev) => {
      if (ev.kb_id !== kb.id) return
      const exists = docsRef.current.some((d) => d.id === ev.document_id)
      if (!exists) {
        // 其他页面或本次上传刚 enqueue 的新文档：补一次列表拉取
        reload()
        return
      }
      setDocs((prev) => prev.map((d) => (
        d.id === ev.document_id
          ? {
            ...d,
            status: (ev.status as DocStatus) ?? d.status,
            ingest_phase: (ev.ingest_phase as KnowledgeDocumentListItem['ingest_phase']) ?? d.ingest_phase,
            processed_chunks: ev.processed_chunks ?? d.processed_chunks,
            total_chunks: ev.total_chunks ?? d.total_chunks,
            chunk_count: ev.chunk_count ?? d.chunk_count,
            embedded_chunks: ev.embedded_chunks ?? d.embedded_chunks,
            error_message: ev.error_message ?? d.error_message,
          }
          : d
      )))
    })
    return stop
  }, [kb.id, reload])

  const doDelete = async () => {
    if (!confirmDelete) return
    const target = confirmDelete
    setConfirmDelete(null)
    try {
      await kbApi.deleteDocument(kb.id, target.id)
      setDocs((prev) => prev.filter((d) => d.id !== target.id))
    } catch (e) {
      setError(errMsg(e, '删除失败'))
    }
  }

  const doRetry = async (doc: KnowledgeDocumentListItem) => {
    try {
      await kbApi.retryDocument(kb.id, doc.id)
      setNote(`已重新提交「${doc.title}」，稍后自动更新状态`)
      window.setTimeout(() => setNote(''), 5000)
      reload()
    } catch (e) {
      setError(errMsg(e, '重新处理失败'))
    }
  }

  const doDownload = async (doc: KnowledgeDocumentListItem) => {
    try {
      await kbApi.downloadDocument(kb.id, doc.id, doc.title)
    } catch (e) {
      setError(errMsg(e, '下载失败'))
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>文档 · {docs.length}</div>
          <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 3 }}>
            文档上传后会自动提取文本、分段并向量化，状态变为「就绪」后可被检索。
          </div>
        </div>
        <Btn variant="ghost" onClick={reload} title="刷新">
          <Icon.Refresh size={15} />
          刷新
        </Btn>
        {kb.can_write && (
          <Btn variant="primary" onClick={() => setUploadOpen(true)}>
            <Icon.Upload size={15} />
            上传文档
          </Btn>
        )}
      </div>

      {note && <div style={{ fontSize: 12.5, color: 'var(--ok)' }}>{note}</div>}
      {error && <ErrorBar text={error} />}

      {loading ? (
        <Hint text="加载中…" />
      ) : docs.length === 0 ? (
        <EmptyState
          title="还没有文档"
          desc="上传 txt / md / pdf / docx 等文件，AI 员工即可检索其中内容。"
          action={kb.can_write ? <Btn variant="primary" onClick={() => setUploadOpen(true)}><Icon.Upload size={15} />上传文档</Btn> : undefined}
        />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {docs.map((d) => (
            <DocRow
              key={d.id}
              doc={d}
              canWrite={kb.can_write}
              onChunks={() => setChunksDoc(d)}
              onRechunk={() => setRechunkDoc(d)}
              onDownload={() => void doDownload(d)}
              onRetry={() => void doRetry(d)}
              onDelete={() => setConfirmDelete(d)}
            />
          ))}
        </div>
      )}

      <UploadModal
        open={uploadOpen}
        kb={kb}
        onClose={() => setUploadOpen(false)}
        onUploaded={reload}
      />

      {chunksDoc && (
        <ChunksModal
          kbId={kb.id}
          doc={chunksDoc}
          canWrite={kb.can_write}
          onClose={() => { setChunksDoc(null); reload() }}
        />
      )}

      {rechunkDoc && (
        <RechunkModal
          kbId={kb.id}
          doc={rechunkDoc}
          onClose={() => setRechunkDoc(null)}
          onDone={() => { setRechunkDoc(null); reload() }}
        />
      )}

      <Modal open={!!confirmDelete} onClose={() => setConfirmDelete(null)} width={400}>
        <div style={{ padding: '22px 24px 16px' }}>
          <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink-900)', marginBottom: 8 }}>删除文档</div>
          <div style={{ fontSize: 13, color: 'var(--ink-500)', lineHeight: 1.65 }}>
            确定删除「{confirmDelete?.title}」？该文档的所有分段将不再参与检索。
          </div>
        </div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, padding: '0 24px 20px' }}>
          <Btn variant="quiet" size="sm" onClick={() => setConfirmDelete(null)}>取消</Btn>
          <Btn
            variant="primary"
            size="sm"
            onClick={() => void doDelete()}
            style={{ background: 'var(--danger)', borderColor: 'var(--danger)' }}
          >
            删除
          </Btn>
        </div>
      </Modal>
    </div>
  )
}

function DocRow({
  doc,
  canWrite,
  onChunks,
  onRechunk,
  onDownload,
  onRetry,
  onDelete,
}: {
  doc: KnowledgeDocumentListItem
  canWrite: boolean
  onChunks: () => void
  onRechunk: () => void
  onDownload: () => void
  onRetry: () => void
  onDelete: () => void
}) {
  const percent = doc.total_chunks > 0
    ? Math.min(100, Math.round((doc.processed_chunks / doc.total_chunks) * 100))
    : 0
  const tone = doc.status === 'ready' ? 'ok' : doc.status === 'failed' ? 'default' : 'run'

  return (
    <div style={{ border: '1px solid var(--line-2)', borderRadius: 11, padding: '11px 13px' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        <Icon.Doc size={16} style={{ color: 'var(--ink-400)', flex: 'none' }} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
            <span
              style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}
            >
              {doc.title}
            </span>
            <Badge tone={tone}>
              {STATUS_LABEL[doc.status]}
              {doc.status === 'processing' && doc.ingest_phase ? ` · ${PHASE_LABEL[doc.ingest_phase] ?? doc.ingest_phase}` : ''}
            </Badge>
            {doc.parse_config_overridden && <Badge tone="info">自定义分段</Badge>}
          </div>
          <div className="mono" style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 3 }}>
            {formatBytes(doc.size_bytes)} · {doc.chunk_count} 段（已向量化 {doc.embedded_chunks}）· {formatTime(doc.created_at)}
          </div>
        </div>
        <Btn variant="quiet" size="sm" onClick={onChunks} title="查看分段">
          <Icon.Sliders size={14} />
          分段
        </Btn>
        {canWrite && (
          <Btn variant="quiet" size="sm" onClick={onRechunk} title="重新分段">
            <Icon.Refresh size={14} />
          </Btn>
        )}
        <Btn variant="quiet" size="sm" onClick={onDownload} title="下载原文件">
          <Icon.Download size={14} />
        </Btn>
        {canWrite && doc.status === 'failed' && (
          <Btn variant="quiet" size="sm" onClick={onRetry} title="重新处理">
            <Icon.Restart size={14} />
          </Btn>
        )}
        {canWrite && (
          <Btn variant="quiet" size="sm" onClick={onDelete} title="删除">
            <Icon.Trash size={14} style={{ color: 'var(--danger)' }} />
          </Btn>
        )}
      </div>

      {doc.status === 'processing' && doc.total_chunks > 0 && (
        <div style={{ height: 3, borderRadius: 2, background: 'var(--hover)', marginTop: 9 }}>
          <div style={{ width: `${percent}%`, height: '100%', borderRadius: 2, background: 'var(--accent)', transition: 'width .3s' }} />
        </div>
      )}
      {doc.status === 'failed' && doc.error_message && (
        <div style={{ fontSize: 11.5, color: 'var(--danger)', marginTop: 7, lineHeight: 1.6 }}>{doc.error_message}</div>
      )}
    </div>
  )
}

function ChunksModal({
  kbId,
  doc,
  canWrite,
  onClose,
}: {
  kbId: string
  doc: KnowledgeDocumentListItem
  canWrite: boolean
  onClose: () => void
}) {
  const [chunks, setChunks] = useState<KnowledgeChunkInfo[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editText, setEditText] = useState('')
  const [adding, setAdding] = useState(false)
  const [newText, setNewText] = useState('')
  const [busy, setBusy] = useState(false)

  const pageCount = Math.max(1, Math.ceil(total / CHUNKS_PAGE_SIZE))

  const load = useCallback((p: number) => {
    setLoading(true)
    setError('')
    kbApi
      .listChunks(kbId, doc.id, p, CHUNKS_PAGE_SIZE)
      .then((res) => { setChunks(res.items); setTotal(res.total); setLoading(false) })
      .catch((e) => { setError(errMsg(e, '加载分段失败')); setLoading(false) })
  }, [kbId, doc.id])

  useEffect(() => { load(page) }, [load, page])

  const saveEdit = async (chunk: KnowledgeChunkInfo) => {
    const text = editText.trim()
    if (!text || busy) return
    setBusy(true)
    try {
      await kbApi.updateChunk(kbId, doc.id, chunk.id, { text })
      setEditingId(null)
      load(page)
    } catch (e) {
      setError(errMsg(e, '保存分段失败'))
    } finally {
      setBusy(false)
    }
  }

  const toggleEnabled = async (chunk: KnowledgeChunkInfo) => {
    try {
      await kbApi.updateChunk(kbId, doc.id, chunk.id, { enabled: !chunk.enabled })
      load(page)
    } catch (e) {
      setError(errMsg(e, '更新分段状态失败'))
    }
  }

  const remove = async (chunk: KnowledgeChunkInfo) => {
    try {
      await kbApi.deleteChunk(kbId, doc.id, chunk.id)
      load(page)
    } catch (e) {
      setError(errMsg(e, '删除分段失败'))
    }
  }

  const submitNew = async () => {
    const text = newText.trim()
    if (!text || busy) return
    setBusy(true)
    try {
      await kbApi.createChunk(kbId, doc.id, text)
      setNewText('')
      setAdding(false)
      // 新分段追加在末尾，跳到最后一页才能看到
      const nextPage = Math.max(1, Math.ceil((total + 1) / CHUNKS_PAGE_SIZE))
      if (nextPage === page) load(page)
      else setPage(nextPage)
    } catch (e) {
      setError(errMsg(e, '新增分段失败'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open onClose={onClose} width={680}>
      <div style={{ padding: '20px 22px 14px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 14 }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 15.5, fontWeight: 700, color: 'var(--ink-900)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
              {doc.title}
            </div>
            <div className="mono" style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 2 }}>
              共 {total} 段 · 第 {page} / {pageCount} 页
            </div>
          </div>
          {canWrite && !adding && (
            <Btn variant="ghost" size="sm" onClick={() => setAdding(true)}>
              <Icon.Plus size={14} />
              新增分段
            </Btn>
          )}
        </div>

        {error && <div style={{ marginBottom: 12 }}><ErrorBar text={error} /></div>}

        {adding && (
          <div style={{ border: '1px solid var(--line-2)', borderRadius: 11, padding: 11, marginBottom: 10, display: 'flex', flexDirection: 'column', gap: 9 }}>
            <TextArea value={newText} onChange={setNewText} rows={4} placeholder="输入新的分段内容" />
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <Btn variant="quiet" size="sm" onClick={() => { setAdding(false); setNewText('') }}>取消</Btn>
              <Btn variant="primary" size="sm" onClick={() => void submitNew()}>{busy ? '保存中…' : '保存'}</Btn>
            </div>
          </div>
        )}

        {loading ? (
          <Hint text="加载中…" />
        ) : chunks.length === 0 ? (
          <Hint text="该文档还没有分段。" />
        ) : (
          <div style={{ maxHeight: '48vh', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 8 }}>
            {chunks.map((c) => (
              <div key={c.id} style={{ border: '1px solid var(--line-2)', borderRadius: 11, padding: '9px 11px', opacity: c.enabled ? 1 : 0.55 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 7, marginBottom: 6 }}>
                  <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)', flex: 1 }}>
                    #{c.ordinal + 1} · {c.char_count} 字符
                  </span>
                  {c.has_embedding ? <Badge tone="ok">已向量化</Badge> : <Badge>未向量化</Badge>}
                  {!c.enabled && <Badge>已停用</Badge>}
                  {canWrite && editingId !== c.id && (
                    <>
                      <Btn variant="quiet" size="sm" onClick={() => { setEditingId(c.id); setEditText(c.text) }} title="编辑">
                        <Icon.Edit size={13} />
                      </Btn>
                      <Btn variant="quiet" size="sm" onClick={() => void toggleEnabled(c)} title={c.enabled ? '停用' : '启用'}>
                        <Icon.Bolt size={13} />
                      </Btn>
                      <Btn variant="quiet" size="sm" onClick={() => void remove(c)} title="删除">
                        <Icon.Trash size={13} style={{ color: 'var(--danger)' }} />
                      </Btn>
                    </>
                  )}
                </div>
                {editingId === c.id ? (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 9 }}>
                    <TextArea value={editText} onChange={setEditText} rows={5} />
                    <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                      <Btn variant="quiet" size="sm" onClick={() => setEditingId(null)}>取消</Btn>
                      <Btn variant="primary" size="sm" onClick={() => void saveEdit(c)}>{busy ? '保存中…' : '保存'}</Btn>
                    </div>
                  </div>
                ) : (
                  <div style={{ fontSize: 12.5, color: 'var(--ink-700)', lineHeight: 1.7, whiteSpace: 'pre-wrap' }}>{c.text}</div>
                )}
              </div>
            ))}
          </div>
        )}

        {pageCount > 1 && (
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 10, marginTop: 12 }}>
            <Btn variant="quiet" size="sm" onClick={() => page > 1 && setPage(page - 1)}>上一页</Btn>
            <span className="mono" style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>{page} / {pageCount}</span>
            <Btn variant="quiet" size="sm" onClick={() => page < pageCount && setPage(page + 1)}>下一页</Btn>
          </div>
        )}
      </div>

      <div style={{ display: 'flex', justifyContent: 'flex-end', padding: '0 22px 20px' }}>
        <Btn variant="ghost" onClick={onClose}>关闭</Btn>
      </div>
    </Modal>
  )
}

function RechunkModal({
  kbId,
  doc,
  onClose,
  onDone,
}: {
  kbId: string
  doc: KnowledgeDocumentListItem
  onClose: () => void
  onDone: () => void
}) {
  const [config, setConfig] = useState<DocumentParseConfig>({
    parse_type: doc.parse_type,
    chunk_size: doc.chunk_size,
    chunk_overlap: doc.chunk_overlap,
  })
  const [preview, setPreview] = useState<ChunkPreviewResult | null>(null)
  const [previewing, setPreviewing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const runPreview = useCallback(async (cfg: DocumentParseConfig) => {
    setPreviewing(true)
    setError('')
    try {
      setPreview(await kbApi.previewDocumentChunks(kbId, doc.id, cfg))
    } catch (e) {
      setError(errMsg(e, '分段预览失败'))
      setPreview(null)
    } finally {
      setPreviewing(false)
    }
  }, [kbId, doc.id])

  useEffect(() => { void runPreview(config) }, [runPreview]) // eslint-disable-line react-hooks/exhaustive-deps

  const apply = async () => {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await kbApi.rechunkDocument(kbId, doc.id, config)
      onDone()
    } catch (e) {
      setError(errMsg(e, '重新分段失败'))
      setBusy(false)
    }
  }

  return (
    <Modal open onClose={() => !busy && onClose()} width={620}>
      <div style={{ padding: '20px 22px 14px' }}>
        <div style={{ fontSize: 15.5, fontWeight: 700, color: 'var(--ink-900)', marginBottom: 4 }}>重新分段</div>
        <div style={{ fontSize: 12, color: 'var(--ink-400)', marginBottom: 14, lineHeight: 1.6 }}>
          应用后会清除「{doc.title}」现有分段并按新配置重新切分与向量化，手工编辑过的分段会丢失。
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <ChunkConfig value={config} onChange={setConfig} disabled={busy} />
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
              <span style={{ flex: 1, fontSize: 12.5, fontWeight: 500, color: 'var(--ink-700)' }}>分段预览</span>
              <Btn variant="ghost" size="sm" onClick={() => void runPreview(config)}>
                <Icon.Refresh size={14} />
                {previewing ? '预览中…' : '重新预览'}
              </Btn>
            </div>
            {previewing ? (
              <Hint text="正在切片…" />
            ) : preview ? (
              <>
                <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginBottom: 6 }}>
                  共 {preview.total} 段{preview.truncated ? '（仅显示前若干段）' : ''}
                </div>
                <div style={{ maxHeight: 240, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 8 }}>
                  {preview.items.map((c) => (
                    <div key={c.ordinal} style={{ border: '1px solid var(--line-2)', borderRadius: 10, padding: '9px 11px' }}>
                      <div className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)', marginBottom: 4 }}>
                        #{c.ordinal + 1} · {c.char_count} 字符
                      </div>
                      <div style={{ fontSize: 12.5, color: 'var(--ink-700)', lineHeight: 1.65, whiteSpace: 'pre-wrap' }}>{c.text}</div>
                    </div>
                  ))}
                </div>
              </>
            ) : (
              <Hint text="暂无预览结果" />
            )}
          </div>
          {error && <ErrorBar text={error} />}
        </div>
      </div>

      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, padding: '0 22px 20px' }}>
        <Btn variant="quiet" onClick={() => !busy && onClose()}>取消</Btn>
        <Btn variant="primary" onClick={() => void apply()}>{busy ? '处理中…' : '应用并重新分段'}</Btn>
      </div>
    </Modal>
  )
}

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

function formatTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}
