// SopPane.tsx — 市场页的「SOP 流程」栏：只读列表 + 编译产物预览。
//
// SOP 的画布编辑器在管理端（admin/pages/SopsPage.tsx），这里不重复搬一套：工作台的
// 用户关心的是「平台上固化了哪些流程、内容是什么」，编流程是另一件事。
import { useEffect, useState } from 'react'
import { Badge, Modal } from '../primitives'
import { Icon } from '../icons'
import { listSops, previewSop, type SopListItem } from './api'
import { ErrorBar, PaneHeader, SearchBox, StateBlock } from './controls'

const STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  published: '已发布',
  archived: '已归档',
}

export function SopPane() {
  const [items, setItems] = useState<SopListItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [search, setSearch] = useState('')

  const [preview, setPreview] = useState<{ sop: SopListItem; md: string } | null>(null)
  const [previewing, setPreviewing] = useState<string | null>(null)

  useEffect(() => {
    listSops()
      .then((list) => { setItems(list); setLoading(false) })
      .catch((e) => { setError(e instanceof Error ? e.message : '加载 SOP 失败'); setLoading(false) })
  }, [])

  const kw = search.trim().toLowerCase()
  const shown = kw
    ? items.filter((s) => s.name.toLowerCase().includes(kw) || (s.description || '').toLowerCase().includes(kw))
    : items

  const openPreview = async (sop: SopListItem) => {
    setPreviewing(sop.id)
    setError('')
    try {
      const p = await previewSop(sop.id)
      setPreview({ sop, md: p.skill_md || '（这个流程还没有可预览的内容）' })
    } catch (e) {
      setError(e instanceof Error ? e.message : '预览失败')
    } finally {
      setPreviewing(null)
    }
  }

  return (
    <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
      <PaneHeader
        title="SOP 流程"
        desc="平台上固化的标准作业流程。发布后会编译成技能，装到员工身上执行；编排流程在管理端做。"
        right={<SearchBox value={search} onChange={setSearch} placeholder="搜索流程名称、描述" />}
      />

      <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '16px 22px 24px' }}>
        {error && <ErrorBar text={error} />}
        {loading && <StateBlock text="正在加载 SOP…" />}
        {!loading && shown.length === 0 && (
          <StateBlock text={kw ? '没有匹配的流程。' : '还没有 SOP 流程。到管理端的「SOP」里编排第一个。'} />
        )}

        {shown.length > 0 && (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(340px, 1fr))', gap: 12 }}>
            {shown.map((s) => (
              <button
                key={s.id}
                onClick={() => void openPreview(s)}
                style={{
                  textAlign: 'left',
                  padding: 15,
                  border: '1px solid var(--line-2)',
                  borderRadius: 13,
                  background: '#fff',
                  cursor: 'pointer',
                  transition: 'border-color .14s',
                }}
                onMouseEnter={(e) => { e.currentTarget.style.borderColor = 'var(--ink-300)' }}
                onMouseLeave={(e) => { e.currentTarget.style.borderColor = 'var(--line-2)' }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <span
                    style={{
                      width: 34,
                      height: 34,
                      borderRadius: 10,
                      background: 'var(--hover)',
                      color: 'var(--ink-700)',
                      display: 'inline-flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      flex: 'none',
                    }}
                  >
                    <Icon.ClipboardList size={18} />
                  </span>
                  <span style={{ flex: 1, minWidth: 0 }}>
                    <span
                      style={{
                        display: 'block',
                        fontSize: 14,
                        fontWeight: 600,
                        color: 'var(--ink-900)',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                      }}
                    >
                      {s.name}
                    </span>
                    <span className="mono" style={{ display: 'block', fontSize: 11, color: 'var(--ink-400)', marginTop: 2 }}>
                      {s.node_count} 个节点 · v{s.version}
                    </span>
                  </span>
                  <Badge tone={s.status === 'published' ? 'ok' : 'default'}>
                    {STATUS_LABEL[s.status] || s.status}
                  </Badge>
                </div>

                <div
                  style={{
                    marginTop: 11,
                    fontSize: 12.5,
                    color: 'var(--ink-500)',
                    lineHeight: 1.6,
                    display: '-webkit-box',
                    WebkitLineClamp: 2,
                    WebkitBoxOrient: 'vertical',
                    overflow: 'hidden',
                  }}
                >
                  {s.description || '暂无描述'}
                </div>

                <div style={{ marginTop: 10, fontSize: 11.5, color: 'var(--ink-400)' }}>
                  {previewing === s.id ? '正在加载预览…' : '点开看流程内容'}
                </div>
              </button>
            ))}
          </div>
        )}
      </div>

      <Modal open={!!preview} onClose={() => setPreview(null)} width={720}>
        <div style={{ display: 'flex', flexDirection: 'column', maxHeight: 'min(680px, 84vh)' }}>
          <div style={{ flex: 'none', display: 'flex', alignItems: 'center', gap: 12, padding: '18px 20px 12px' }}>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 16.5, fontWeight: 600, color: 'var(--ink-900)' }}>{preview?.sop.name}</div>
              <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 3 }}>
                流程发布后编译成的技能内容
              </div>
            </div>
            <button
              onClick={() => setPreview(null)}
              style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', padding: 6, borderRadius: 8, cursor: 'pointer', display: 'flex' }}
            >
              <Icon.Close size={18} />
            </button>
          </div>
          <pre
            className="mono"
            style={{
              flex: 1,
              minHeight: 0,
              overflow: 'auto',
              margin: 0,
              padding: '14px 20px 20px',
              fontSize: 12,
              lineHeight: 1.7,
              color: 'var(--ink-700)',
              whiteSpace: 'pre-wrap',
              wordBreak: 'break-word',
            }}
          >
            {preview?.md}
          </pre>
        </div>
      </Modal>
    </div>
  )
}
