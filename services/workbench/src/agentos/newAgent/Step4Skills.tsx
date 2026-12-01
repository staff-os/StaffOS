// Step4Skills.tsx — 第 4 步 · 技能：默认勾选「协同底座」的技能。
// 技能清单在本文件维护，名称和说明从 GET /skills 加载。
// 默认全勾选，可增减。
// 安装在创建成功后按勾选逐个 POST /instances/{id}/skills/install（见 NewAgentWizard 提交流程）。
// 注意：这条路径只服务「从空白创建」。走模板创建时技能由后端部署流水线按 spec 安装，
// 本步骤会被跳过，避免同一批技能被前后端各装一次。
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Icon } from '../icons'
import { api } from '@/lib/api'
import { SkillCard, Switch } from '../agentEdit/skills/SkillCard'
import type { WizardData } from './types'

// 默认安装协同底座。文档产出、信息检索等技能由模板分配，也可加载完整基础包。
const INIT_SKILLS = [
  'staffos-blackboard-tools', 'staffos-shared-files',
  'staffos-knowledge-base', 'staffos-proposals', 'akr-decomposer',
]

const FULL_SKILLS = [
  ...INIT_SKILLS, 'staffos-performance-reader', 'staffos-skill-discovery',
  'minimax-docx', 'minimax-pdf', 'minimax-xlsx', 'pptx-generator', 'multi-search-engine',
  'tencent-docs', 'tencent-meeting-skill', 'capability-evolver', 'skill-creator', 'find-skills',
]

interface SkillDict { slug: string; name: string; short_description?: string; description?: string }

export function Step4Skills({
  data,
  onChange,
}: {
  data: WizardData
  onChange: (patch: Partial<WizardData>) => void
}) {
  const { t } = useTranslation()
  const [slugs, setSlugs] = useState<string[]>([])
  const [fullSlugs, setFullSlugs] = useState<string[]>([])
  const [meta, setMeta] = useState<Record<string, { name: string; description: string }>>({})
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let alive = true
    setLoading(true)
    api
      .get<SkillDict[]>('/skills?page=1&page_size=100&sort=popularity')
      .catch(() => ({ data: [] as SkillDict[] }))
      .then((ge) => {
        if (!alive) return
        const m: Record<string, { name: string; description: string }> = {}
        for (const skill of ge.data || []) {
          m[skill.slug] = { name: skill.name || skill.slug, description: skill.short_description || skill.description || '' }
        }
        setSlugs(INIT_SKILLS)
        setFullSlugs(FULL_SKILLS)
        setMeta(m)
        // 默认全勾选（仅首次进入、用户尚未改动时）。
        if (data.skillSlugs.length === 0) onChange({ skillSlugs: INIT_SKILLS })
        setLoading(false)
      })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 加入完整基础包的技能，并选中所有已加载的技能。
  const loadFullPack = () => {
    const merged = [...slugs]
    for (const s of fullSlugs) if (!merged.includes(s)) merged.push(s)
    setSlugs(merged)
    onChange({ skillSlugs: merged })
  }
  const fullPackLoaded = fullSlugs.length > 0 && fullSlugs.every((s) => slugs.includes(s))

  const checked = new Set(data.skillSlugs)
  const toggle = (slug: string) => {
    const next = new Set(checked)
    if (next.has(slug)) next.delete(slug)
    else next.add(slug)
    onChange({ skillSlugs: [...next] })
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 13, fontWeight: 600, color: 'var(--ink-700)' }}>
          <Icon.Skill size={15} />
          协同底座 · 已选 {checked.size} / {slugs.length}
        </div>
        <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 4 }}>
          所有智能体的公共基础能力，默认全部启用，创建后自动安装。文档处理、搜索等按角色配置的技能，
          建议改用模板创建，或在创建后到技能页按需添加。
        </div>
        {!loading && !fullPackLoaded && (
          <button
            onClick={loadFullPack}
            style={{
              marginTop: 8, border: '1px solid var(--line)', background: 'transparent',
              color: 'var(--ink-700)', fontSize: 12, padding: '5px 10px', borderRadius: 7, cursor: 'pointer',
            }}
          >
            {t('skillPack.loadFull', { count: fullSlugs.length })}
          </button>
        )}
      </div>

      {loading ? (
        <div style={{ padding: '50px 8px', textAlign: 'center', fontSize: 13, color: 'var(--ink-400)' }}>加载中…</div>
      ) : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0,1fr))', gap: 12 }}>
          {slugs.map((slug) => (
            <SkillCard
              key={slug}
              seed={slug}
              name={meta[slug]?.name || slug}
              description={meta[slug]?.description || ''}
              right={<Switch on={checked.has(slug)} onClick={() => toggle(slug)} />}
            />
          ))}
        </div>
      )}
    </div>
  )
}
