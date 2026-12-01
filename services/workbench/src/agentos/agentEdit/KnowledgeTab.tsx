// KnowledgeTab.tsx — 智能体的知识库关联管理。
// AI员工只能检索这里显式关联的知识库（后端 permissions 对 agent 身份按关联裁决，
// 不继承创建者的可见性），所以这个页面就是它的检索范围本身。
import { useCallback, useEffect, useState } from 'react'
import { Icon } from '../icons'
import { Badge, Btn, Modal } from '../primitives'
import { api } from '@/lib/api'
import * as kbApi from '../knowledge/api'
import { Checkbox, EmptyState, ErrorBar, Hint, TextInput, errMsg } from '../knowledge/controls'
import type { KnowledgeBaseListItem } from '../knowledge/types'

export function KnowledgeTab({
  agentId,
  onCountChange,
  readOnly = false,
}: {
  agentId: string
  onCountChange?: (n: number) => void
  readOnly?: boolean
}) {
  const [linked, setLinked] = useState<KnowledgeBaseListItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [note, setNote] = useState('')
  const [manageOpen, setManageOpen] = useState(false)

  const reload = useCallback(() => {
    setError('')
    api
      .get<KnowledgeBaseListItem[]>(`/instances/${agentId}/knowledge-bases`)
      .then(({ data }) => {
        const items = data || []
        setLinked(items)
        onCountChange?.(items.length)
        setLoading(false)
      })
      .catch((e) => {
        setError(errMsg(e, '加载已关联知识库失败'))
        setLoading(false)
      })
  }, [agentId, onCountChange])

  useEffect(() => { setLoading(true); reload() }, [reload])

  const unlink = async (kbId: string) => {
    const next = linked.filter((k) => k.id !== kbId).map((k) => k.id)
    try {
      await api.put(`/instances/${agentId}/knowledge-bases`, { kb_ids: next })
      setNote('已解除关联')
      window.setTimeout(() => setNote(''), 3000)
      reload()
    } catch (e) {
      setError(errMsg(e, '解除关联失败'))
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink-900)' }}>知识库</div>
          <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 4, lineHeight: 1.65 }}>
            该智能体只能检索这里关联的知识库。未关联的库即使对你可见，它也读不到。
          </div>
        </div>
        {!readOnly && (
          <Btn variant="ghost" onClick={() => setManageOpen(true)} style={{ flex: 'none' }}>
            <Icon.Plus size={15} />
            管理关联
          </Btn>
        )}
      </div>

      {note && <div style={{ fontSize: 12.5, color: 'var(--ok)' }}>{note}</div>}
      {error && <ErrorBar text={error} />}

      {loading ? (
        <Hint text="加载中…" />
      ) : linked.length === 0 ? (
        <EmptyState
          title="尚未关联任何知识库"
          desc="关联后，该智能体在对话中就能检索这些资料。可在左侧「知识库」页新建，再回到这里关联。"
          action={readOnly ? undefined : <Btn variant="primary" onClick={() => setManageOpen(true)}><Icon.Plus size={15} />管理关联</Btn>}
        />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {linked.map((kb) => (
            <div
              key={kb.id}
              style={{ display: 'flex', alignItems: 'center', gap: 11, border: '1px solid var(--line-2)', borderRadius: 11, padding: '11px 13px' }}
            >
              <Icon.Book size={17} style={{ color: 'var(--ink-400)', flex: 'none' }} />
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
                  <span
                    style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}
                  >
                    {kb.name}
                  </span>
                  {kb.provider === 'external' && <Badge tone="info">外部</Badge>}
                </div>
                <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 3, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                  {kb.document_count} 篇文档{kb.description ? ` · ${kb.description}` : ''}
                </div>
              </div>
              {!readOnly && (
                <Btn variant="quiet" size="sm" onClick={() => void unlink(kb.id)} title="解除关联">
                  <Icon.Close size={14} />
                </Btn>
              )}
            </div>
          ))}
        </div>
      )}

      <ManageModal
        open={manageOpen}
        agentId={agentId}
        linkedIds={linked.map((k) => k.id)}
        onClose={() => setManageOpen(false)}
        onSaved={() => { setManageOpen(false); reload() }}
      />
    </div>
  )
}

function ManageModal({
  open,
  agentId,
  linkedIds,
  onClose,
  onSaved,
}: {
  open: boolean
  agentId: string
  linkedIds: string[]
  onClose: () => void
  onSaved: () => void
}) {
  const [all, setAll] = useState<KnowledgeBaseListItem[]>([])
  const [selected, setSelected] = useState<string[]>(linkedIds)
  const [keyword, setKeyword] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    setSelected(linkedIds)
    setKeyword('')
    setError('')
    setLoading(true)
    kbApi
      .listKbs()
      .then((items) => { setAll(items); setLoading(false) })
      .catch((e) => { setError(errMsg(e, '加载知识库列表失败')); setLoading(false) })
    // linkedIds 是新数组引用，放进依赖会每次渲染重跑；只在弹窗开启时同步一次。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  const toggle = (id: string) => {
    setSelected((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const save = async () => {
    if (saving) return
    setSaving(true)
    setError('')
    try {
      await api.put(`/instances/${agentId}/knowledge-bases`, { kb_ids: selected })
      onSaved()
    } catch (e) {
      // 后端会校验读权限、跨组织、私有库归属，直接展示它的文案
      setError(errMsg(e, '保存失败'))
    } finally {
      setSaving(false)
    }
  }

  const kw = keyword.trim().toLowerCase()
  const visible = kw
    ? all.filter((k) => k.name.toLowerCase().includes(kw) || k.description.toLowerCase().includes(kw))
    : all

  return (
    <Modal open={open} onClose={() => !saving && onClose()} width={520}>
      <div style={{ padding: '20px 22px 14px' }}>
        <div style={{ fontSize: 15.5, fontWeight: 700, color: 'var(--ink-900)', marginBottom: 4 }}>管理知识库关联</div>
        <div style={{ fontSize: 12, color: 'var(--ink-400)', marginBottom: 14, lineHeight: 1.6 }}>
          勾选的知识库会成为该智能体的检索范围，已选 {selected.length} 个。
        </div>

        <TextInput value={keyword} onChange={setKeyword} placeholder="搜索知识库" />

        <div style={{ marginTop: 10, maxHeight: '46vh', overflowY: 'auto', border: '1px solid var(--line-2)', borderRadius: 11, padding: 6 }}>
          {loading ? (
            <Hint text="加载中…" />
          ) : visible.length === 0 ? (
            <Hint text={all.length === 0 ? '还没有任何知识库，请先在左侧「知识库」页创建。' : '没有匹配的知识库。'} />
          ) : (
            visible.map((kb) => (
              <Checkbox
                key={kb.id}
                checked={selected.includes(kb.id)}
                onChange={() => toggle(kb.id)}
                label={
                  <span style={{ display: 'flex', alignItems: 'center', gap: 7, minWidth: 0 }}>
                    <span style={{ whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{kb.name}</span>
                    {kb.provider === 'external' && <Badge tone="info">外部</Badge>}
                    <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)', flex: 'none' }}>
                      {kb.document_count} 篇
                    </span>
                  </span>
                }
              />
            ))
          )}
        </div>

        {error && <div style={{ marginTop: 12 }}><ErrorBar text={error} /></div>}
      </div>

      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, padding: '0 22px 20px' }}>
        <Btn variant="quiet" onClick={() => !saving && onClose()}>取消</Btn>
        <Btn variant="primary" onClick={() => void save()}>{saving ? '保存中…' : '保存'}</Btn>
      </div>
    </Modal>
  )
}
