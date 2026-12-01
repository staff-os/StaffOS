// MemoryTab.tsx — 记忆管理 Tab：展示 AI 员工的长期记忆文件，支持查看、编辑和整合
import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Icon } from '../icons'
import { Btn } from '../primitives'
import { api } from '@/lib/api'

interface MemoryEntry {
  path: string
  title: string
  content: string
  created_at: string | null
  source: string
}

/** 一次记忆整理作业。output 是**提案**，采纳之前源记忆一个字没动。 */
interface Consolidation {
  id: string
  status: string
  output: string | null
  error: string | null
  adopted_at: string | null
  adopted_path: string | null
}

interface MemoryStatus {
  instance_id: string
  entry_count: number
  last_consolidated_at: string | null
  interests: string[]
  digest_available: boolean
  proactive_enabled: boolean
  /** 记忆只读策略：后端所有写记忆的路径一律拒绝。与下面那个 readOnly 权限位无关 */
  memory_read_only: boolean
}

/** 轮询一条整理作业直到它跑完。超时按「还在跑」返回，用户可以再点一次看结果。 */
async function waitForJob(agentId: string, jobId: string): Promise<Consolidation | null> {
  const deadline = Date.now() + 5 * 60 * 1000
  let last: Consolidation | null = null
  while (Date.now() < deadline) {
    const res = await api.get<Consolidation[]>(`/instances/${agentId}/memory/consolidations?limit=5`)
    last = (res.data ?? []).find((j) => j.id === jobId) ?? last
    if (last && last.status !== 'pending' && last.status !== 'running') return last
    await new Promise((r) => setTimeout(r, 2000))
  }
  return last
}

export function MemoryTab({ agentId, readOnly }: { agentId: string; readOnly: boolean }) {
  const { t } = useTranslation()
  const [entries, setEntries] = useState<MemoryEntry[]>([])
  const [status, setStatus] = useState<MemoryStatus | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [expandedPath, setExpandedPath] = useState<string | null>(null)
  const [editingPath, setEditingPath] = useState<string | null>(null)
  const [editContent, setEditContent] = useState('')
  const [consolidating, setConsolidating] = useState(false)
  // 整理产出的提案。摆在这儿等用户决定采不采纳——不采纳就什么都没发生。
  const [proposal, setProposal] = useState<Consolidation | null>(null)
  const [adopting, setAdopting] = useState(false)
  const [saving, setSaving] = useState(false)
  const [proactiveEnabled, setProactiveEnabled] = useState(false)
  const [togglingProactive, setTogglingProactive] = useState(false)
  // 记忆只读**策略**（后端门禁），与 props 上那个表示「当前用户没有编辑权」的
  // readOnly 是两码事，别混。
  const [memoryReadOnly, setMemoryReadOnly] = useState(false)
  const [togglingReadOnly, setTogglingReadOnly] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [listRes, statusRes] = await Promise.all([
        api.get<{ entries: MemoryEntry[]; total: number }>(`/instances/${agentId}/memory?limit=20`),
        api.get<MemoryStatus>(`/instances/${agentId}/memory/status`),
      ])
      setEntries(listRes.data?.entries ?? [])
      setStatus(statusRes.data ?? null)
      setProactiveEnabled(statusRes.data?.proactive_enabled ?? false)
      setMemoryReadOnly(statusRes.data?.memory_read_only ?? false)
    } catch (e) {
      setError(e instanceof Error ? e.message : t('memory.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [agentId])

  useEffect(() => {
    void load()
  }, [load])

  const handleToggleProactive = async () => {
    if (togglingProactive) return
    setTogglingProactive(true)
    const prev = proactiveEnabled
    setProactiveEnabled(!prev)
    try {
      await api.patch(`/instances/${agentId}/proactive/enabled`, { enabled: !prev })
    } catch (e) {
      setProactiveEnabled(prev)
      setError(e instanceof Error ? e.message : t('memory.proactiveToggleFailed'))
    } finally {
      setTogglingProactive(false)
    }
  }

  const handleToggleReadOnly = async () => {
    if (togglingReadOnly) return
    setTogglingReadOnly(true)
    const prev = memoryReadOnly
    setMemoryReadOnly(!prev)
    try {
      await api.patch(`/instances/${agentId}/memory-read-only`, { read_only: !prev })
    } catch (e) {
      setMemoryReadOnly(prev)
      setError(e instanceof Error ? e.message : '切换记忆只读失败')
    } finally {
      setTogglingReadOnly(false)
    }
  }

  const handleConsolidate = async () => {
    if (consolidating) return
    setConsolidating(true)
    setError('')
    try {
      // 这一步**不写记忆**：排一条作业，拿回来的是提案，采纳与否由用户定。
      const res = await api.post<Consolidation>(`/instances/${agentId}/memory/consolidate`)
      const queued = res.data ?? null
      // 作业在后台跑（带上会话输入之后要几十秒），轮询到它落地为止。
      const job = queued ? await waitForJob(agentId, queued.id) : null
      setProposal(job)
      if (job && job.status !== 'completed') {
        setError(job.error || t('memory.consolidateFailed'))
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : t('memory.consolidateFailed'))
    } finally {
      setConsolidating(false)
    }
  }

  const handleAdopt = async () => {
    if (!proposal || adopting) return
    setAdopting(true)
    setError('')
    try {
      await api.post(`/instances/${agentId}/memory/consolidations/${proposal.id}/adopt`)
      setProposal(null)
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : t('memory.adoptFailed'))
    } finally {
      setAdopting(false)
    }
  }

  const handleEdit = (entry: MemoryEntry) => {
    setEditingPath(entry.path)
    setEditContent(entry.content)
    setExpandedPath(null)
  }

  const handleSave = async () => {
    if (!editingPath || saving) return
    setSaving(true)
    try {
      // Extract the relative path from the full path (strip workspace root)
      const pathParts = editingPath.split('/')
      // The API expects path relative to workspace root, e.g. "memory/2026-08-12/123456.md"
      const relPath = pathParts.slice(-3).join('/') // memory/YYYY-MM-DD/filename.md
      await api.put(`/instances/${agentId}/memory/${relPath}`, { content: editContent })
      setEditingPath(null)
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : t('memory.saveFailed'))
    } finally {
      setSaving(false)
    }
  }

  const formatDate = (iso: string | null) => {
    if (!iso) return ''
    try {
      const d = new Date(iso)
      return d.toLocaleDateString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' })
    } catch {
      return ''
    }
  }

  if (loading) {
    return (
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 48, color: 'var(--ink-400)', fontSize: 14 }}>
        {t('memory.loading')}
      </div>
    )
  }

  if (error && entries.length === 0) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12, padding: 48 }}>
        <span style={{ color: 'var(--danger)', fontSize: 14 }}>{error}</span>
        <Btn variant="ghost" onClick={() => void load()}>{t('memory.retry')}</Btn>
      </div>
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 24 }}>
      {/* 整合状态卡片 */}
      {status && (
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 16,
            padding: '16px 20px',
            background: 'var(--hover)',
            borderRadius: 12,
            border: '1px solid var(--line)',
          }}
        >
          <Icon.Brain size={24} style={{ color: 'var(--ink-600)' }} />
          <div style={{ flex: 1, display: 'flex', gap: 24, fontSize: 13, color: 'var(--ink-600)' }}>
            <span>{t('memory.entries')}: <strong style={{ color: 'var(--ink-900)' }}>{status.entry_count}</strong></span>
            {status.last_consolidated_at && (
              <span>{t('memory.lastConsolidated')}: <strong style={{ color: 'var(--ink-900)' }}>{formatDate(status.last_consolidated_at)}</strong></span>
            )}
            {status.interests.length > 0 && (
              <span>{t('memory.interests')}: <strong style={{ color: 'var(--ink-900)' }}>{status.interests.slice(0, 3).join('、')}</strong></span>
            )}
          </div>
          {!readOnly && (
            <Btn
              variant="ghost"
              onClick={handleConsolidate}
              disabled={consolidating}
              style={{ flex: 'none' }}
            >
              {consolidating ? t('memory.consolidating') : t('memory.consolidate')}
            </Btn>
          )}
        </div>
      )}

      {/* 整理提案：整理**不改源**，这里是待采纳的新版本 */}
      {proposal && proposal.status === 'completed' && (
        <div
          style={{
            padding: '16px 20px',
            background: 'var(--hover)',
            borderRadius: 12,
            border: '1px solid var(--line)',
            display: 'flex',
            flexDirection: 'column',
            gap: 12,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
            <strong style={{ fontSize: 13 }}>{t('memory.proposalTitle')}</strong>
            <span style={{ fontSize: 12, color: 'var(--ink-600)' }}>
              {t('memory.proposalHint')}
            </span>
          </div>
          <pre
            style={{
              margin: 0, maxHeight: 320, overflow: 'auto', fontSize: 12,
              whiteSpace: 'pre-wrap', wordBreak: 'break-word',
              color: 'var(--ink-900)',
            }}
          >
            {proposal.output}
          </pre>
          <div style={{ display: 'flex', gap: 8 }}>
            <Btn onClick={handleAdopt} disabled={adopting || readOnly}>
              {adopting ? t('memory.adopting') : t('memory.adopt')}
            </Btn>
            <Btn variant="ghost" onClick={() => setProposal(null)} disabled={adopting}>
              {t('memory.discard')}
            </Btn>
          </div>
        </div>
      )}

      {/* 主动跟进开关 */}
      {!readOnly && (
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 16,
            padding: '16px 20px',
            borderRadius: 12,
            border: '1px solid var(--line)',
            background: proactiveEnabled ? 'var(--hover)' : 'transparent',
          }}
        >
          <Icon.Send size={20} style={{ color: proactiveEnabled ? 'var(--ink-600)' : 'var(--ink-300)', flex: 'none' }} />
          <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: 2 }}>
            <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-800)' }}>{t('memory.proactiveFollowUp')}</span>
            <span style={{ fontSize: 12, color: 'var(--ink-400)' }}>{t('memory.proactiveHint')}</span>
          </div>
          <button
            onClick={handleToggleProactive}
            disabled={togglingProactive}
            style={{
              flex: 'none',
              width: 40,
              height: 22,
              borderRadius: 11,
              border: 'none',
              background: proactiveEnabled ? 'var(--accent)' : 'var(--ink-200)',
              position: 'relative',
              cursor: togglingProactive ? 'wait' : 'pointer',
              transition: 'background .2s',
              padding: 0,
            }}
          >
            <span
              style={{
                position: 'absolute',
                top: 2,
                left: proactiveEnabled ? 20 : 2,
                width: 18,
                height: 18,
                borderRadius: '50%',
                background: '#fff',
                transition: 'left .2s',
                boxShadow: '0 1px 3px rgba(0,0,0,0.2)',
              }}
            />
          </button>
        </div>
      )}

      {/* 记忆只读开关 */}
      {!readOnly && (
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 16,
            padding: '16px 20px',
            borderRadius: 12,
            border: '1px solid var(--line)',
            background: memoryReadOnly ? 'var(--hover)' : 'transparent',
          }}
        >
          <Icon.Shield size={20} style={{ color: memoryReadOnly ? 'var(--ink-600)' : 'var(--ink-300)', flex: 'none' }} />
          <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: 2 }}>
            <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-800)' }}>记忆只读</span>
            <span style={{ fontSize: 12, color: 'var(--ink-400)' }}>
              开启后不再写入任何新记忆。处理不可信内容（外部网页、用户上传的文件）的
              员工建议开启——让那些内容写进长期记忆，等于把一次性的提示注入变成常驻的。
            </span>
          </div>
          <button
            onClick={handleToggleReadOnly}
            disabled={togglingReadOnly}
            style={{
              flex: 'none',
              width: 40,
              height: 22,
              borderRadius: 11,
              border: 'none',
              background: memoryReadOnly ? 'var(--accent)' : 'var(--ink-200)',
              position: 'relative',
              cursor: togglingReadOnly ? 'wait' : 'pointer',
              transition: 'background .2s',
              padding: 0,
            }}
          >
            <span
              style={{
                position: 'absolute',
                top: 2,
                left: memoryReadOnly ? 20 : 2,
                width: 18,
                height: 18,
                borderRadius: '50%',
                background: '#fff',
                transition: 'left .2s',
                boxShadow: '0 1px 3px rgba(0,0,0,0.2)',
              }}
            />
          </button>
        </div>
      )}

      {/* 空状态 */}
      {entries.length === 0 ? (
        <div
          style={{
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            gap: 8,
            padding: 48,
            color: 'var(--ink-400)',
            fontSize: 14,
          }}
        >
          <Icon.Brain size={32} style={{ opacity: 0.4 }} />
          <span>{t('memory.emptyTitle')}</span>
          <span style={{ fontSize: 12, color: 'var(--ink-300)' }}>{t('memory.emptyHint')}</span>
        </div>
      ) : (
        <>
          <h3 style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink-700)', margin: 0 }}>{t('memory.dailyMemories')}</h3>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {entries.map((entry, idx) => (
              <div
                key={`${entry.path}-${idx}`}
                style={{
                  border: '1px solid var(--line)',
                  borderRadius: 10,
                  overflow: 'hidden',
                }}
              >
                {/* 记忆条目头部 */}
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: 12,
                    padding: '12px 16px',
                    cursor: 'pointer',
                    background: expandedPath === entry.path ? 'var(--hover)' : 'transparent',
                    transition: 'background .12s',
                  }}
                  onClick={() => setExpandedPath(expandedPath === entry.path ? null : entry.path)}
                >
                  <span className="mono" style={{ fontSize: 11, color: 'var(--ink-400)', flex: 'none' }}>
                    {formatDate(entry.created_at)}
                  </span>
                  <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-800)', flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {entry.title}
                  </span>
                  <span style={{ fontSize: 11, color: 'var(--ink-400)', flex: 'none', maxWidth: 200, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {entry.content.slice(0, 80)}…
                  </span>
                  {!readOnly && (
                    <span onClick={(e) => e.stopPropagation()} style={{ flex: 'none' }}>
                      <Btn
                        variant="quiet"
                        onClick={() => handleEdit(entry)}
                        style={{ fontSize: 12 }}
                      >
                        {t('memory.edit')}
                      </Btn>
                    </span>
                  )}
                </div>
                {/* 展开内容 */}
                {expandedPath === entry.path && (
                  <div
                    style={{
                      padding: '12px 16px',
                      borderTop: '1px solid var(--line)',
                      fontSize: 13,
                      lineHeight: 1.6,
                      color: 'var(--ink-700)',
                      whiteSpace: 'pre-wrap',
                      maxHeight: 300,
                      overflowY: 'auto',
                    }}
                  >
                    {entry.content}
                  </div>
                )}
              </div>
            ))}
          </div>
        </>
      )}

      {/* 编辑弹窗 */}
      {editingPath && (
        <div
          style={{
            position: 'fixed',
            inset: 0,
            background: 'rgba(0,0,0,0.3)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 1000,
          }}
          onClick={() => !saving && setEditingPath(null)}
        >
          <div
            style={{
              background: '#fff',
              borderRadius: 12,
              padding: 24,
              width: 640,
              maxWidth: '90vw',
              maxHeight: '80vh',
              display: 'flex',
              flexDirection: 'column',
              gap: 16,
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <h3 style={{ fontSize: 15, fontWeight: 700, margin: 0 }}>{t('memory.editMemory')}</h3>
            <textarea
              value={editContent}
              onChange={(e) => setEditContent(e.target.value)}
              style={{
                flex: 1,
                minHeight: 300,
                padding: 12,
                border: '1px solid var(--line)',
                borderRadius: 8,
                fontSize: 13,
                lineHeight: 1.6,
                fontFamily: 'inherit',
                resize: 'vertical',
              }}
            />
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <Btn variant="quiet" onClick={() => setEditingPath(null)} disabled={saving}>
                {t('memory.cancel')}
              </Btn>
              <Btn variant="primary" onClick={handleSave} disabled={saving}>
                {saving ? t('memory.saving') : t('memory.save')}
              </Btn>
            </div>
          </div>
        </div>
      )}

      {error && entries.length > 0 && (
        <div style={{ fontSize: 12, color: 'var(--danger)' }}>{error}</div>
      )}
    </div>
  )
}
