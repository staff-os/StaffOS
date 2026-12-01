// UploadModal.tsx — 文档上传向导（选文件 → 分段配置与预览 → 上传）。
// 对齐 portal 的 components/knowledge/KnowledgeUploadModal.vue：分段配置默认继承
// 知识库设置，用户改动后按文档级配置上传（后端存 parse_config_overridden）。
import { useEffect, useRef, useState } from 'react'
import { Icon } from '../icons'
import { Btn, Modal } from '../primitives'
import * as kbApi from './api'
import { ChunkConfig } from './ChunkConfig'
import { ErrorBar, Hint, errMsg } from './controls'
import type { ChunkPreviewResult, DocumentParseConfig, KnowledgeBaseInfo } from './types'

const ACCEPT = '.txt,.md,.markdown,.pdf,.docx,.csv,.json,.html,.htm'
const STEPS = ['选择文件', '分段设置', '上传'] as const

interface FileState {
  file: File
  percent: number
  status: 'pending' | 'uploading' | 'done' | 'failed'
  error?: string
}

export function UploadModal({
  open,
  kb,
  onClose,
  onUploaded,
}: {
  open: boolean
  kb: KnowledgeBaseInfo
  onClose: () => void
  onUploaded: () => void
}) {
  const [step, setStep] = useState<1 | 2 | 3>(1)
  const [files, setFiles] = useState<FileState[]>([])
  const [config, setConfig] = useState<DocumentParseConfig>({
    parse_type: kb.parse_type,
    chunk_size: kb.chunk_size,
    chunk_overlap: kb.chunk_overlap,
  })
  const [touched, setTouched] = useState(false)
  const [preview, setPreview] = useState<ChunkPreviewResult | null>(null)
  const [previewing, setPreviewing] = useState(false)
  const [error, setError] = useState('')
  const fileRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (!open) return
    setStep(1)
    setFiles([])
    setConfig({ parse_type: kb.parse_type, chunk_size: kb.chunk_size, chunk_overlap: kb.chunk_overlap })
    setTouched(false)
    setPreview(null)
    setError('')
  }, [open, kb.parse_type, kb.chunk_size, kb.chunk_overlap])

  const addFiles = (list: FileList | null) => {
    if (!list) return
    const picked = Array.from(list).map<FileState>((file) => ({ file, percent: 0, status: 'pending' }))
    setFiles((prev) => [...prev, ...picked])
    setError('')
  }

  // 预览用第一个文件试切片，避免多文件时反复请求
  const runPreview = async () => {
    if (files.length === 0) return
    setPreviewing(true)
    setError('')
    try {
      setPreview(await kbApi.previewChunksFromFile(kb.id, files[0].file, config))
    } catch (e) {
      setError(errMsg(e, '分段预览失败'))
      setPreview(null)
    } finally {
      setPreviewing(false)
    }
  }

  const goStep2 = () => {
    if (files.length === 0) { setError('请先选择文件'); return }
    setStep(2)
    void runPreview()
  }

  const startUpload = async () => {
    setStep(3)
    setError('')
    // 用户没动过分段设置时不传文档级配置，沿用知识库默认
    const parseConfig = touched ? config : null
    for (let i = 0; i < files.length; i++) {
      setFiles((prev) => prev.map((f, idx) => (idx === i ? { ...f, status: 'uploading' } : f)))
      try {
        await kbApi.uploadDocument(kb.id, files[i].file, parseConfig, (percent) => {
          setFiles((prev) => prev.map((f, idx) => (idx === i ? { ...f, percent } : f)))
        })
        setFiles((prev) => prev.map((f, idx) => (idx === i ? { ...f, status: 'done', percent: 100 } : f)))
      } catch (e) {
        setFiles((prev) => prev.map((f, idx) => (
          idx === i ? { ...f, status: 'failed', error: errMsg(e, '上传失败') } : f
        )))
      }
    }
    onUploaded()
  }

  const allDone = files.length > 0 && files.every((f) => f.status === 'done' || f.status === 'failed')
  const uploading = step === 3 && !allDone

  return (
    <Modal open={open} onClose={() => !uploading && onClose()} width={620}>
      <div style={{ padding: '20px 22px 14px' }}>
        <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)', marginBottom: 14 }}>上传文档</div>

        {/* 步骤条 */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 18 }}>
          {STEPS.map((label, i) => {
            const n = (i + 1) as 1 | 2 | 3
            const active = step >= n
            return (
              <div key={label} style={{ display: 'flex', alignItems: 'center', gap: 8, flex: i < STEPS.length - 1 ? 1 : 'none' }}>
                <span
                  className="mono"
                  style={{
                    width: 22,
                    height: 22,
                    borderRadius: '50%',
                    flex: 'none',
                    display: 'inline-flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    fontSize: 11.5,
                    background: active ? 'var(--accent)' : 'var(--hover)',
                    color: active ? '#fff' : 'var(--ink-400)',
                  }}
                >
                  {n}
                </span>
                <span style={{ fontSize: 12.5, fontWeight: active ? 600 : 500, color: active ? 'var(--ink-900)' : 'var(--ink-400)' }}>
                  {label}
                </span>
                {i < STEPS.length - 1 && <span style={{ flex: 1, height: 1, background: 'var(--line-2)' }} />}
              </div>
            )
          })}
        </div>

        {step === 1 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <input
              ref={fileRef}
              type="file"
              multiple
              accept={ACCEPT}
              style={{ display: 'none' }}
              onChange={(e) => { addFiles(e.target.files); e.target.value = '' }}
            />
            <button
              onClick={() => fileRef.current?.click()}
              style={{
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                gap: 8,
                padding: '30px 16px',
                border: '1px dashed var(--line-2)',
                borderRadius: 12,
                background: 'transparent',
                cursor: 'pointer',
              }}
            >
              <Icon.Upload size={22} style={{ color: 'var(--ink-400)' }} />
              <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-700)' }}>点击选择文件</span>
              <span style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>
                支持 txt / md / pdf / docx / csv / json / html，可多选
              </span>
            </button>
            {files.length > 0 && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                {files.map((f, i) => (
                  <div
                    key={`${f.file.name}-${i}`}
                    style={{ display: 'flex', alignItems: 'center', gap: 9, padding: '8px 10px', border: '1px solid var(--line-2)', borderRadius: 9 }}
                  >
                    <Icon.File size={15} style={{ color: 'var(--ink-400)', flex: 'none' }} />
                    <span style={{ flex: 1, minWidth: 0, fontSize: 13, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                      {f.file.name}
                    </span>
                    <span className="mono" style={{ fontSize: 11, color: 'var(--ink-400)' }}>{formatBytes(f.file.size)}</span>
                    <Btn variant="quiet" size="sm" onClick={() => setFiles((prev) => prev.filter((_, idx) => idx !== i))} title="移除">
                      <Icon.Close size={14} />
                    </Btn>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {step === 2 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <ChunkConfig
              value={config}
              onChange={(v) => { setConfig(v); setTouched(true) }}
            />
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
                <span style={{ flex: 1, fontSize: 12.5, fontWeight: 500, color: 'var(--ink-700)' }}>
                  分段预览{files.length > 1 ? `（以「${files[0].file.name}」为例）` : ''}
                </span>
                <Btn variant="ghost" size="sm" onClick={() => void runPreview()}>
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
                  <div style={{ maxHeight: 260, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 8 }}>
                    {preview.items.map((c) => (
                      <div key={c.ordinal} style={{ border: '1px solid var(--line-2)', borderRadius: 10, padding: '9px 11px' }}>
                        <div className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)', marginBottom: 4 }}>
                          #{c.ordinal + 1} · {c.char_count} 字符
                        </div>
                        <div style={{ fontSize: 12.5, color: 'var(--ink-700)', lineHeight: 1.65, whiteSpace: 'pre-wrap' }}>
                          {c.text}
                        </div>
                      </div>
                    ))}
                  </div>
                </>
              ) : (
                <Hint text="暂无预览结果" />
              )}
            </div>
          </div>
        )}

        {step === 3 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {files.map((f, i) => (
              <div key={`${f.file.name}-${i}`} style={{ border: '1px solid var(--line-2)', borderRadius: 10, padding: '9px 11px' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 9 }}>
                  <Icon.File size={15} style={{ color: 'var(--ink-400)', flex: 'none' }} />
                  <span style={{ flex: 1, minWidth: 0, fontSize: 13, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                    {f.file.name}
                  </span>
                  <span
                    className="mono"
                    style={{ fontSize: 11, color: f.status === 'failed' ? 'var(--danger)' : f.status === 'done' ? 'var(--ok)' : 'var(--ink-400)' }}
                  >
                    {f.status === 'done' ? '已入库排队' : f.status === 'failed' ? '失败' : `${f.percent}%`}
                  </span>
                </div>
                {f.status === 'uploading' && (
                  <div style={{ height: 3, borderRadius: 2, background: 'var(--hover)', marginTop: 7 }}>
                    <div style={{ width: `${f.percent}%`, height: '100%', borderRadius: 2, background: 'var(--accent)', transition: 'width .2s' }} />
                  </div>
                )}
                {f.error && <div style={{ fontSize: 11.5, color: 'var(--danger)', marginTop: 5 }}>{f.error}</div>}
              </div>
            ))}
            {allDone && (
              <div style={{ fontSize: 12.5, color: 'var(--ink-400)', lineHeight: 1.6 }}>
                文档已进入解析队列，稍后会在列表中自动更新为「就绪」。
              </div>
            )}
          </div>
        )}

        {error && <div style={{ marginTop: 12 }}><ErrorBar text={error} /></div>}
      </div>

      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 10, padding: '0 22px 20px' }}>
        {step === 2 && <Btn variant="quiet" onClick={() => setStep(1)}>上一步</Btn>}
        {step === 1 && (
          <>
            <Btn variant="quiet" onClick={onClose}>取消</Btn>
            <Btn variant="primary" onClick={goStep2}>下一步</Btn>
          </>
        )}
        {step === 2 && <Btn variant="primary" onClick={() => void startUpload()}>开始上传</Btn>}
        {step === 3 && (
          <Btn variant="primary" onClick={() => !uploading && onClose()}>
            {uploading ? '上传中…' : '完成'}
          </Btn>
        )}
      </div>
    </Modal>
  )
}

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}
