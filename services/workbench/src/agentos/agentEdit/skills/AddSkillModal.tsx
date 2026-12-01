// AddSkillModal.tsx — 「为「X」添加技能」弹窗：我的技能(启用/禁用) / 技能广场(安装) + 搜索 + 分类 + 上传。
// - 我的技能：复用 SkillsTab 传入的已安装列表 + 开关(写 openclaw skills.entries.enabled)。
// - 技能广场：GET /skills 检索 + 固定中文分类(客户端按 category 过滤) + 安装(POST instances/{id}/skills/install)。
// - 上传：.zip/.skill 包 → POST skills/manual-from-zip(file + instance_id) 直接安装到当前实例。
import { useEffect, useRef, useState } from 'react'
import { Star } from 'lucide-react'
import { Icon } from '../../icons'
import { Badge, Btn, Modal } from '../../primitives'
import { api } from '@/lib/api'
import type { SkillItem } from '../SkillsTab'
import { SkillCard, Switch } from './SkillCard'
// 分类表与市场条目类型跟「智能体市场」的技能栏共用一份，免得两处分类各改各的。
import { CATEGORIES, type MarketSkill } from '@/agentos/market/skillSearch'

type Pane = 'mine' | 'market'

const PAGE_SIZE = 24

export function AddSkillModal({
  open,
  agentId,
  agentName,
  initialPane,
  installed,
  disabledSet,
  onToggle,
  onClose,
  reload,
}: {
  open: boolean
  agentId: string
  agentName: string
  initialPane: Pane
  installed: SkillItem[]
  disabledSet: Set<string>
  onToggle: (skillName: string) => void
  onClose: () => void
  reload: () => void
}) {
  const [pane, setPane] = useState<Pane>(initialPane)
  const [search, setSearch] = useState('')
  const [cat, setCat] = useState('全部')

  const [marketSkills, setMarketSkills] = useState<MarketSkill[]>([])
  const [page, setPage] = useState(1)
  const [hasMore, setHasMore] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [busySlug, setBusySlug] = useState<string | null>(null)
  const [justInstalled, setJustInstalled] = useState<Set<string>>(new Set())

  const fileRef = useRef<HTMLInputElement>(null)
  const [uploading, setUploading] = useState(false)
  const [notice, setNotice] = useState('')

  useEffect(() => {
    if (open) {
      setPane(initialPane)
      setNotice('')
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  // 技能广场检索（按搜索词翻页；分类在客户端过滤）。
  const fetchMarket = (kw: string, p: number) => {
    setLoading(true)
    setError('')
    const q = kw.trim() ? `&keyword=${encodeURIComponent(kw.trim())}` : ''
    api
      .get<MarketSkill[]>(`/skills?page=${p}&page_size=${PAGE_SIZE}&sort=popularity${q}`)
      .then(({ data }) => {
        const list = data || []
        setMarketSkills((prev) => (p === 1 ? list : [...prev, ...list]))
        setHasMore(list.length === PAGE_SIZE)
        setLoading(false)
      })
      .catch((e) => {
        setError(e instanceof Error ? e.message : '加载技能广场失败')
        setLoading(false)
      })
  }

  useEffect(() => {
    if (!open || pane !== 'market') return
    setPage(1)
    const h = setTimeout(() => fetchMarket(search, 1), 250)
    return () => clearTimeout(h)
  }, [open, pane, search])

  const installedSlugs = new Set(installed.map((s) => s.skill_name))
  const catCats = CATEGORIES.find((c) => c.label === cat)?.cats
  const shown = marketSkills.filter((g) => !catCats || (g.category ? catCats.includes(g.category) : false))

  const install = async (g: MarketSkill) => {
    if (busySlug) return
    setBusySlug(g.slug)
    setError('')
    try {
      await api.post(`/instances/${agentId}/skills/install`, { skill_slug: g.slug })
      setJustInstalled((prev) => new Set(prev).add(g.slug))
      setNotice(`已开始安装「${g.name}」，学习完成并重启后生效。`)
      reload()
    } catch (e) {
      setError(e instanceof Error ? e.message : '安装失败')
    } finally {
      setBusySlug(null)
    }
  }

  const onPickFile = async (f: File | undefined) => {
    if (!f) return
    setUploading(true)
    setError('')
    setNotice('')
    try {
      const form = new FormData()
      form.append('file', f)
      form.append('instance_id', agentId)
      const { data } = await api.upload<{ name?: string }>(`/skills/manual-from-zip`, form)
      setNotice(`已上传并安装「${data?.name || f.name}」，重启后生效。`)
      reload()
    } catch (e) {
      setError(e instanceof Error ? e.message : '上传失败')
    } finally {
      setUploading(false)
    }
  }

  return (
    <Modal open={open} onClose={onClose} width={920}>
      <div style={{ display: 'flex', flexDirection: 'column', height: 'min(680px, 84vh)' }}>
        {/* header */}
        <div style={{ flex: 'none', display: 'flex', alignItems: 'center', gap: 14, padding: '18px 22px 0' }}>
          <div style={{ flex: 1, fontSize: 19, fontWeight: 700, color: 'var(--ink-900)' }}>
            为「{agentName}」添加技能
          </div>
          <button onClick={onClose} style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', padding: 7, borderRadius: 8, cursor: 'pointer', display: 'flex' }}>
            <Icon.Close size={20} />
          </button>
        </div>

        {/* tabs + search + upload */}
        <div style={{ flex: 'none', display: 'flex', alignItems: 'center', gap: 16, padding: '14px 22px 14px' }}>
          <Tab label="我的技能" on={pane === 'mine'} onClick={() => setPane('mine')} />
          <Tab label="技能广场" on={pane === 'market'} onClick={() => setPane('market')} />
          <div style={{ flex: 1 }} />
          <div style={{ position: 'relative', width: 280 }}>
            <Icon.Search size={15} style={{ position: 'absolute', left: 12, top: 11, color: 'var(--ink-400)' }} />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder={pane === 'market' ? '搜索技能广场中的技能' : '搜索技能'}
              style={{ width: '100%', height: 37, border: '1px solid var(--line-2)', borderRadius: 10, padding: '0 12px 0 34px', fontSize: 13, color: 'var(--ink-900)', outline: 'none', background: '#fff', fontFamily: 'var(--font-sans)' }}
            />
          </div>
          <input ref={fileRef} type="file" accept=".zip,.skill,.tar,.tar.gz,.tgz" style={{ display: 'none' }} onChange={(e) => { void onPickFile(e.target.files?.[0]); e.target.value = '' }} />
          <Btn variant="ghost" onClick={() => fileRef.current?.click()}>
            <Icon.Plus size={15} />
            {uploading ? '上传中…' : '上传技能'}
          </Btn>
        </div>

        {/* market category chips */}
        {pane === 'market' && (
          <div style={{ flex: 'none', display: 'flex', flexWrap: 'wrap', gap: 8, padding: '0 22px 14px' }}>
            {CATEGORIES.map((c) => {
              const on = cat === c.label
              return (
                <button
                  key={c.label}
                  onClick={() => setCat(c.label)}
                  style={{ height: 30, padding: '0 14px', borderRadius: 16, border: '1px solid', borderColor: on ? 'var(--ink-900)' : 'var(--line-2)', background: on ? 'var(--ink-900)' : '#fff', color: on ? '#fff' : 'var(--ink-600)', fontSize: 12.5, fontWeight: 500, cursor: 'pointer', transition: 'all .14s' }}
                >
                  {c.label}
                </button>
              )
            })}
          </div>
        )}

        {notice && (
          <div style={{ flex: 'none', margin: '0 22px 12px', padding: '9px 13px', borderRadius: 9, background: 'var(--ok-bg)', color: 'var(--ok)', fontSize: 12.5 }}>{notice}</div>
        )}

        {/* body */}
        <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', overflowX: 'hidden', padding: '0 22px 22px' }}>
          {pane === 'mine' ? (
            installed.length === 0 ? (
              <Hint text="该智能体暂无技能，去「技能广场」安装或上传一个。" />
            ) : (
              <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1fr)', gap: 12 }}>
                {installed.map((s) => (
                  <SkillCard
                    key={s.skill_name}
                    seed={s.skill_name}
                    name={s.name}
                    version={s.instance_skill?.installed_version || s.skill?.version}
                    description={s.description}
                    meta={<Badge tone={s.type === 'hub' ? 'default' : 'info'}>{s.type === 'hub' ? '技能市场' : '自习得'}</Badge>}
                    right={<Switch on={!disabledSet.has(s.skill_name)} onClick={() => onToggle(s.skill_name)} />}
                  />
                ))}
              </div>
            )
          ) : error && marketSkills.length === 0 ? (
            <Hint text={error} danger />
          ) : loading && marketSkills.length === 0 ? (
            <Hint text="加载中…" />
          ) : shown.length === 0 ? (
            <Hint text="该分类下暂无技能，试试搜索或切换到「全部」。" />
          ) : (
            <>
              <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1fr)', gap: 12 }}>
                {shown.map((g) => {
                  const done = installedSlugs.has(g.slug) || justInstalled.has(g.slug)
                  return (
                    <SkillCard
                      key={g.id}
                      seed={g.slug}
                      name={g.name}
                      version={g.version ? `v${g.version}` : undefined}
                      description={g.short_description || g.description || ''}
                      meta={
                        <span style={{ display: 'flex', alignItems: 'center', gap: 10, fontSize: 11.5, color: 'var(--ink-400)' }}>
                          {g.source_registry && g.source_registry !== 'local' && (
                            <Badge tone="info">{g.source_registry_name || g.source_registry}</Badge>
                          )}
                          {typeof g.avg_rating === 'number' && g.avg_rating > 0 && (
                            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 3 }}>
                              <Star size={11} />
                              {g.avg_rating.toFixed(1)}
                            </span>
                          )}
                          {typeof g.install_count === 'number' && g.install_count > 0 && <span>↓ {g.install_count}</span>}
                        </span>
                      }
                      right={
                        done ? (
                          <Badge tone="ok">已安装</Badge>
                        ) : (
                          <Btn variant="primary" size="sm" onClick={() => install(g)}>
                            {busySlug === g.slug ? '安装中…' : '安装'}
                          </Btn>
                        )
                      }
                    />
                  )
                })}
              </div>
              {hasMore && !catCats && (
                <div style={{ display: 'flex', justifyContent: 'center', marginTop: 16 }}>
                  <Btn variant="ghost" onClick={() => { const np = page + 1; setPage(np); fetchMarket(search, np) }}>
                    {loading ? '加载中…' : '加载更多'}
                  </Btn>
                </div>
              )}
              {error && <div style={{ marginTop: 12, fontSize: 12.5, color: 'var(--danger)' }}>{error}</div>}
            </>
          )}
        </div>
      </div>
    </Modal>
  )
}

function Tab({ label, on, onClick }: { label: string; on: boolean; onClick: () => void }) {
  return (
    <button
      onClick={onClick}
      style={{ border: 'none', background: 'transparent', padding: '4px 0', fontSize: 15, fontWeight: on ? 700 : 500, color: on ? 'var(--ink-900)' : 'var(--ink-400)', cursor: 'pointer', borderBottom: on ? '2px solid var(--ink-900)' : '2px solid transparent' }}
    >
      {label}
    </button>
  )
}

function Hint({ text, danger }: { text: string; danger?: boolean }) {
  return <div style={{ padding: '56px 8px', textAlign: 'center', fontSize: 13, color: danger ? 'var(--danger)' : 'var(--ink-400)' }}>{text}</div>
}
