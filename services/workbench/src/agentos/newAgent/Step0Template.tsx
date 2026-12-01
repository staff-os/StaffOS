// Step0Template.tsx — 第 1 步 · 选模板：给用户一个称职的起点，而不是一张白纸。
// 数据：GET /instance-templates。选中后用模板的 spec 摘要预填引擎与规格，
// 技能不在这里预填 —— 走模板创建时由后端部署流水线按 spec 安装（见 Step4Skills 顶部注释）。
import { useEffect, useState } from 'react'
import { Icon } from '../icons'
import { api } from '@/lib/api'
import { PreflightList } from './PreflightList'
import type { TemplateItem, WizardData } from './types'

export function Step0Template({
  data,
  onChange,
}: {
  data: WizardData
  onChange: (patch: Partial<WizardData>) => void
}) {
  const [templates, setTemplates] = useState<TemplateItem[]>([])
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let alive = true
    api
      .get<TemplateItem[]>('/instance-templates?page=1&page_size=50')
      .catch(() => ({ data: [] as TemplateItem[] }))
      .then((res) => {
        if (!alive) return
        setTemplates(res.data || [])
        setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [])

  const selectTemplate = (tpl: TemplateItem) => {
    const summary = tpl.spec_summary
    // 只预填 runtime / specKey：spec 与 storageGi 由 Step2Runtime 按 specKey 解析，
    // 这里再算一遍只会和它打架。
    onChange({
      mode: 'template',
      flow: 'quick',
      templateId: tpl.id,
      templateSlug: tpl.slug,
      name: data.name || tpl.name,
      description: data.description || tpl.short_description || '',
      runtime: summary?.runtime || data.runtime,
      specKey: summary?.spec_key || data.specKey,
      // 技能交给后端按 spec 安装，这里清空避免前后端各装一次
      skillSlugs: [],
    })
  }

  const selectBlank = () => {
    onChange({ mode: 'blank', flow: 'full', templateId: '', templateSlug: '' })
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div style={{ fontSize: 12.5, color: 'var(--ink-400)' }}>
        模板自带角色设定、工作方法与配套技能，创建后即可直接干活。也可以从空白开始，自己一步步配。
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0,1fr))', gap: 12 }}>
        <TemplateCard
          title="从空白创建"
          subtitle="只装协同底座，角色设定与技能自行配置"
          selected={data.mode === 'blank'}
          onClick={selectBlank}
        />
        {templates.map((tpl) => (
          <TemplateCard
            key={tpl.id}
            title={tpl.name}
            subtitle={tpl.short_description || tpl.description || ''}
            badge={tpl.author === 'platform' ? '官方' : undefined}
            meta={metaLine(tpl)}
            selected={data.templateId === tpl.id}
            onClick={() => selectTemplate(tpl)}
          />
        ))}
      </div>

      {loading && (
        <div style={{ padding: '30px 8px', textAlign: 'center', fontSize: 13, color: 'var(--ink-400)' }}>加载模板…</div>
      )}

      {data.mode === 'template' && data.templateId && (
        <>
          <FlowPicker flow={data.flow} onPick={(flow) => onChange({ flow })} />
          <PreflightList templateId={data.templateId} runtime={data.runtime} specKey={data.specKey} />
        </>
      )}
    </div>
  )
}

/** 快速 / 自定义的分支选择。只在选中模板后出现 —— 空白创建没有默认值可套。 */
function FlowPicker({ flow, onPick }: { flow: WizardData['flow']; onPick: (f: WizardData['flow']) => void }) {
  const opts: { key: WizardData['flow']; title: string; desc: string }[] = [
    { key: 'quick', title: '快速创建', desc: '集群、镜像版本、大模型都用默认值，填个名字就能开工' },
    { key: 'full', title: '自定义配置', desc: '逐步选择工作引擎、大模型与知识库' },
  ]
  return (
    <div style={{ display: 'flex', gap: 10 }}>
      {opts.map((o) => (
        <button
          key={o.key}
          onClick={() => onPick(o.key)}
          style={{
            flex: 1, minWidth: 0, textAlign: 'left', cursor: 'pointer', borderRadius: 10,
            padding: '10px 12px', display: 'flex', flexDirection: 'column', gap: 3,
            border: `1px solid ${flow === o.key ? 'var(--accent)' : 'var(--line-2)'}`,
            background: flow === o.key ? 'var(--hover)' : 'transparent',
          }}
        >
          <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-900)' }}>{o.title}</span>
          <span style={{ fontSize: 11.5, color: 'var(--ink-400)', lineHeight: 1.55 }}>{o.desc}</span>
        </button>
      ))}
    </div>
  )
}

function metaLine(tpl: TemplateItem): string {
  const parts: string[] = []
  const count = tpl.spec_summary?.skill_count
  if (count) parts.push(`${count} 项技能`)
  if (tpl.spec_summary?.runtime) parts.push(tpl.spec_summary.runtime)
  return parts.join(' · ')
}

function TemplateCard({
  title,
  subtitle,
  badge,
  meta,
  selected,
  onClick,
}: {
  title: string
  subtitle: string
  badge?: string
  meta?: string
  selected: boolean
  onClick: () => void
}) {
  return (
    <button
      onClick={onClick}
      style={{
        textAlign: 'left',
        border: `1px solid ${selected ? 'var(--accent)' : 'var(--line)'}`,
        background: selected ? 'var(--hover)' : 'transparent',
        borderRadius: 11,
        padding: '12px 13px',
        cursor: 'pointer',
        display: 'flex',
        flexDirection: 'column',
        gap: 5,
        minWidth: 0,
      }}
    >
      <span style={{ display: 'flex', alignItems: 'center', gap: 7, minWidth: 0 }}>
        <Icon.Agent size={15} />
        <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {title}
        </span>
        {badge && (
          <span style={{ fontSize: 11, color: 'var(--accent)', border: '1px solid var(--line)', borderRadius: 5, padding: '0 5px', flex: 'none' }}>
            {badge}
          </span>
        )}
      </span>
      <span style={{ fontSize: 12, color: 'var(--ink-400)', lineHeight: 1.55 }}>{subtitle}</span>
      {meta && <span style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>{meta}</span>}
    </button>
  )
}
