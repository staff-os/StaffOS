// AddSopModal.tsx — 「为「X」添加 SOP」弹窗：列出已发布的 SOP + 搜索 + 一键安装。
// - 数据来自 GET /sops?status=published（管理端 sopApi.list）
// - 安装走 POST /sops/{sop_id}/install（复用 Skill 安装管线）
// - 已安装的 SOP 显示 Badge，不可重复安装
import { useEffect, useState } from 'react'
import { Icon } from '../../icons'
import { Badge, Btn, Modal } from '../../primitives'
import { sopApi, type SopListItem, type InstanceSopItem } from '@/admin/api'
import { SkillCard } from '../skills/SkillCard'

export function AddSopModal({
  open,
  agentId,
  agentName,
  installed,
  onClose,
  reload,
}: {
  open: boolean
  agentId: string
  agentName: string
  installed: InstanceSopItem[]
  onClose: () => void
  reload: () => void
}) {
  const [sops, setSops] = useState<SopListItem[]>([])
  const [search, setSearch] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [busyId, setBusyId] = useState<string | null>(null)
  const [notice, setNotice] = useState('')

  useEffect(() => {
    if (!open) return
    setNotice('')
    setLoading(true)
    setError('')
    sopApi
      .list({ status: 'published', page_size: 100 })
      .then(({ data }) => {
        setSops(data || [])
        setLoading(false)
      })
      .catch((e) => {
        setError(e instanceof Error ? e.message : '加载 SOP 列表失败')
        setLoading(false)
      })
  }, [open])

  const installedSopIds = new Set(installed.filter((s) => s.sop_id).map((s) => s.sop_id))

  const filtered = search.trim()
    ? sops.filter((s) =>
        s.name.toLowerCase().includes(search.trim().toLowerCase()) ||
        s.slug.toLowerCase().includes(search.trim().toLowerCase())
      )
    : sops

  const install = async (sop: SopListItem) => {
    if (busyId) return
    setBusyId(sop.id)
    setError('')
    setNotice('')
    try {
      await sopApi.install(sop.id, agentId)
      setNotice(`已开始安装 SOP「${sop.name}」，重启实例后生效`)
      reload()
    } catch (e) {
      setError(e instanceof Error ? e.message : '安装失败')
    } finally {
      setBusyId(null)
    }
  }

  return (
    <Modal open={open} onClose={onClose} width={720}>
      <div style={{ display: 'flex', flexDirection: 'column', height: 'min(600px, 80vh)' }}>
        {/* header */}
        <div style={{ flex: 'none', display: 'flex', alignItems: 'center', gap: 14, padding: '18px 22px 0' }}>
          <div style={{ flex: 1, fontSize: 19, fontWeight: 700, color: 'var(--ink-900)' }}>
            为「{agentName}」添加 SOP
          </div>
          <button onClick={onClose} style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', padding: 7, borderRadius: 8, cursor: 'pointer', display: 'flex' }}>
            <Icon.Close size={20} />
          </button>
        </div>

        {/* search */}
        <div style={{ flex: 'none', display: 'flex', alignItems: 'center', gap: 12, padding: '14px 22px' }}>
          <div style={{ position: 'relative', flex: 1 }}>
            <Icon.Search size={15} style={{ position: 'absolute', left: 12, top: 11, color: 'var(--ink-400)' }} />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索 SOP 名称..."
              style={{ width: '100%', height: 37, border: '1px solid var(--line-2)', borderRadius: 10, padding: '0 12px 0 34px', fontSize: 13, color: 'var(--ink-900)', outline: 'none', background: '#fff', fontFamily: 'var(--font-sans)' }}
            />
          </div>
        </div>

        {notice && (
          <div style={{ flex: 'none', margin: '0 22px 12px', padding: '9px 13px', borderRadius: 9, background: 'var(--ok-bg)', color: 'var(--ok)', fontSize: 12.5 }}>{notice}</div>
        )}

        {/* body */}
        <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', overflowX: 'hidden', padding: '0 22px 22px' }}>
          {error && sops.length === 0 ? (
            <Hint text={error} danger />
          ) : loading ? (
            <Hint text="加载中…" />
          ) : filtered.length === 0 ? (
            <Hint text={search.trim() ? '未找到匹配的 SOP' : '暂无已发布的 SOP，请先在管理后台创建并发布 SOP'} />
          ) : (
            <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 12 }}>
              {filtered.map((sop) => {
                const done = installedSopIds.has(sop.id)
                return (
                  <SkillCard
                    key={sop.id}
                    seed={sop.slug}
                    name={sop.name}
                    version={`v${sop.version}`}
                    description={sop.description || ''}
                    meta={
                      <span style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 11.5, color: 'var(--ink-400)' }}>
                        <Badge tone="info">SOP</Badge>
                        <span>{sop.node_count} 节点</span>
                      </span>
                    }
                    right={
                      done ? (
                        <Badge tone="ok">已安装</Badge>
                      ) : (
                        <Btn variant="primary" size="sm" onClick={() => void install(sop)}>
                          {busyId === sop.id ? '安装中…' : '安装'}
                        </Btn>
                      )
                    }
                  />
                )
              })}
            </div>
          )}
          {error && sops.length > 0 && (
            <div style={{ marginTop: 12, fontSize: 12.5, color: 'var(--danger)' }}>{error}</div>
          )}
        </div>
      </div>
    </Modal>
  )
}

function Hint({ text, danger }: { text: string; danger?: boolean }) {
  return <div style={{ padding: '56px 8px', textAlign: 'center', fontSize: 13, color: danger ? 'var(--danger)' : 'var(--ink-400)' }}>{text}</div>
}
