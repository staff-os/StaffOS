// SkillMarketPane.tsx — 市场页的「技能」栏：检索 + 分类过滤 + 装到某位员工。
//
// 技能是按实例安装的，市场页没有「当前员工」这个上下文，所以安装按钮先弹一个员工
// 选择器，选完才发 install。
import { useEffect, useState } from 'react'
import { Btn, Modal } from '../primitives'
import { Icon } from '../icons'
import { AgentAvatarWithStatus } from '../agentStatus'
import { SkillCard } from '../agentEdit/skills/SkillCard'
import { useAgents } from '../useAgentos'
import { CATEGORIES, fetchMarketSkills, filterByCategory, type MarketSkill } from './skillSearch'
import { installSkill } from './api'
import { Chip, ErrorBar, Notice, PaneHeader, SearchBox, StateBlock } from './controls'

const PAGE_SIZE = 24

export function SkillMarketPane() {
  const agents = useAgents()
  const [search, setSearch] = useState('')
  const [cat, setCat] = useState('全部')
  const [list, setList] = useState<MarketSkill[]>([])
  const [page, setPage] = useState(1)
  const [hasMore, setHasMore] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  // 安装：先选人。pickFor 记着要装哪个技能。
  const [pickFor, setPickFor] = useState<MarketSkill | null>(null)
  const [busySlug, setBusySlug] = useState<string | null>(null)

  const load = (kw: string, p: number) => {
    setLoading(true)
    setError('')
    fetchMarketSkills(kw, p, PAGE_SIZE)
      .then((items) => {
        setList((prev) => (p === 1 ? items : [...prev, ...items]))
        setHasMore(items.length === PAGE_SIZE)
        setLoading(false)
      })
      .catch((e) => {
        setError(e instanceof Error ? e.message : '加载技能失败')
        setLoading(false)
      })
  }

  // 搜索词变了重新从第一页拉，防抖 250ms。
  useEffect(() => {
    setPage(1)
    const h = setTimeout(() => load(search, 1), 250)
    return () => clearTimeout(h)
  }, [search])

  const shown = filterByCategory(list, cat)

  const doInstall = async (agentId: string, agentName: string) => {
    const skill = pickFor
    if (!skill) return
    setPickFor(null)
    setBusySlug(skill.slug)
    setError('')
    setNotice('')
    try {
      await installSkill(agentId, skill.slug)
      setNotice(`已把「${skill.name}」交给${agentName}，学习完成并重启后生效。`)
    } catch (e) {
      setError(e instanceof Error ? e.message : '安装失败')
    } finally {
      setBusySlug(null)
    }
  }

  return (
    <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
      <PaneHeader
        title="技能"
        desc="平台可用的技能。装到某位员工名下之后，他在对话里就能用。"
        right={<SearchBox value={search} onChange={setSearch} placeholder="搜索技能名称、描述" />}
      />

      <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '0 22px 24px' }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, padding: '14px 0 16px' }}>
          {CATEGORIES.map((c) => (
            <Chip key={c.label} label={c.label} on={cat === c.label} onClick={() => setCat(c.label)} />
          ))}
        </div>

        {notice && <Notice text={notice} onClose={() => setNotice('')} />}
        {error && <ErrorBar text={error} />}

        {loading && list.length === 0 && <StateBlock text="正在加载技能…" />}
        {!loading && shown.length === 0 && (
          <StateBlock
            text={
              search || cat !== '全部'
                ? '没有匹配的技能。换个关键词或分类试试。'
                : '还没有可用的技能。配置了外部技能源之后，这里会列出可安装的技能。'
            }
          />
        )}

        {shown.length > 0 && (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(320px, 1fr))', gap: 12 }}>
            {shown.map((s) => (
              <SkillCard
                key={s.slug}
                seed={s.slug}
                name={s.name}
                version={s.version}
                description={s.short_description || s.description || '暂无描述'}
                meta={
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10, fontSize: 11.5, color: 'var(--ink-400)' }}>
                    {s.source_registry_name && <span>{s.source_registry_name}</span>}
                    <span className="mono">{s.install_count ?? 0} 次安装</span>
                  </span>
                }
                right={
                  <Btn variant="ghost" size="sm" disabled={busySlug === s.slug} onClick={() => setPickFor(s)}>
                    {busySlug === s.slug ? '安装中…' : '安装到…'}
                  </Btn>
                }
              />
            ))}
          </div>
        )}

        {hasMore && !loading && (
          <div style={{ display: 'flex', justifyContent: 'center', padding: '18px 0 4px' }}>
            <Btn
              variant="ghost"
              onClick={() => {
                const next = page + 1
                setPage(next)
                load(search, next)
              }}
            >
              加载更多
            </Btn>
          </div>
        )}
      </div>

      {/* 技能装给谁 */}
      <Modal open={!!pickFor} onClose={() => setPickFor(null)} width={420}>
        <div style={{ padding: '18px 20px 8px', display: 'flex', alignItems: 'center', gap: 12 }}>
          <div style={{ flex: 1, fontSize: 16.5, fontWeight: 600, color: 'var(--ink-900)' }}>
            把「{pickFor?.name}」交给谁
          </div>
          <button
            onClick={() => setPickFor(null)}
            style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', padding: 6, borderRadius: 8, cursor: 'pointer', display: 'flex' }}
          >
            <Icon.Close size={18} />
          </button>
        </div>
        <div style={{ padding: '0 20px 6px', fontSize: 12.5, color: 'var(--ink-500)', lineHeight: 1.6 }}>
          技能按员工安装。选中的员工会学习这个技能，学完重启后在对话里可用。
        </div>
        <div style={{ maxHeight: 340, overflowY: 'auto', padding: '10px 12px 18px' }}>
          {agents.map((a) => (
            <button
              key={a.id}
              onClick={() => void doInstall(a.id, a.name)}
              style={{
                width: '100%',
                display: 'flex',
                alignItems: 'center',
                gap: 10,
                padding: '8px 10px',
                border: 'none',
                borderRadius: 9,
                background: 'transparent',
                cursor: 'pointer',
                textAlign: 'left',
              }}
              onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--hover)' }}
              onMouseLeave={(e) => { e.currentTarget.style.background = 'transparent' }}
            >
              <AgentAvatarWithStatus agent={a} size={28} radius={9} ring="#fff" />
              <span style={{ flex: 1, minWidth: 0 }}>
                <span style={{ display: 'block', fontSize: 13.5, fontWeight: 500, color: 'var(--ink-900)' }}>{a.name}</span>
                <span style={{ display: 'block', fontSize: 11.5, color: 'var(--ink-400)' }}>{a.tagline || a.desc}</span>
              </span>
            </button>
          ))}
          {agents.length === 0 && (
            <div style={{ padding: '14px 10px', fontSize: 12.5, color: 'var(--ink-400)' }}>
              还没有智能体，先去「智能体管理」建一个。
            </div>
          )}
        </div>
      </Modal>
    </div>
  )
}
