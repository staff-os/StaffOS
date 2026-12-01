// MarketView.tsx — 智能体市场：四类智能体资源收在一页，左边挑类别，右边是那一类的内容。
//
// 原来这四类散在三处：技能只能在某个员工的编辑面板里装，MCP 只能按员工逐个配，SOP 只有
// 管理端能看，只有知识库有自己的入口。要看平台上有什么能力，得先挑一个员工——顺序反了。
import { useState } from 'react'
import { Icon } from '../icons'
import { KnowledgeView } from '../knowledge/KnowledgeView'
import { KnowledgeDetail } from '../knowledge/KnowledgeDetail'
import { SkillMarketPane } from './SkillMarketPane'
import { McpPane } from './McpPane'
import { SopPane } from './SopPane'

export type MarketCat = 'skill' | 'mcp' | 'sop' | 'kb'

const CATS: { id: MarketCat; icon: keyof typeof Icon; label: string; sub: string }[] = [
  { id: 'skill', icon: 'Skill', label: '技能', sub: '探索与安装' },
  { id: 'mcp', icon: 'Plugin', label: 'MCP 连接', sub: '外部工具与服务' },
  { id: 'sop', icon: 'ClipboardList', label: 'SOP 流程', sub: '可复用的作业流程' },
  { id: 'kb', icon: 'Book', label: '知识库', sub: '沉淀与共享知识' },
]

export function MarketView({ initialCat = 'skill' }: { initialCat?: MarketCat }) {
  const [cat, setCat] = useState<MarketCat>(initialCat)
  // 知识库进详情页时留在这一栏里，不占用外层的视图状态。
  const [kbId, setKbId] = useState<string | null>(null)

  return (
    <div style={{ flex: 1, minWidth: 0, height: '100%', display: 'flex', background: '#fff' }}>
      {/* 类别栏 */}
      <nav
        style={{
          width: 226,
          flex: 'none',
          borderRight: '1px solid var(--line)',
          background: 'var(--canvas)',
          padding: '18px 10px',
          overflowY: 'auto',
        }}
      >
        <div style={{ padding: '0 10px 12px', fontSize: 11.5, fontWeight: 600, color: 'var(--ink-400)', letterSpacing: '.04em' }}>
          智能体资源
        </div>
        {CATS.map((c) => {
          const on = cat === c.id
          const Glyph = Icon[c.icon]
          return (
            <button
              key={c.id}
              onClick={() => {
                setCat(c.id)
                if (c.id !== 'kb') setKbId(null)
              }}
              style={{
                width: '100%',
                display: 'flex',
                alignItems: 'center',
                gap: 11,
                padding: '9px 10px',
                marginBottom: 2,
                border: 'none',
                borderRadius: 9,
                cursor: 'pointer',
                textAlign: 'left',
                background: on ? 'var(--active)' : 'transparent',
                transition: 'background .12s',
              }}
              onMouseEnter={(e) => { if (!on) e.currentTarget.style.background = 'var(--hover)' }}
              onMouseLeave={(e) => { if (!on) e.currentTarget.style.background = 'transparent' }}
            >
              <Glyph size={17} style={{ color: on ? 'var(--ink-900)' : 'var(--ink-500)', flex: 'none' }} />
              <span style={{ flex: 1, minWidth: 0 }}>
                <span style={{ display: 'block', fontSize: 13.5, fontWeight: on ? 600 : 500, color: 'var(--ink-900)' }}>
                  {c.label}
                </span>
                <span style={{ display: 'block', fontSize: 11.5, color: 'var(--ink-400)', marginTop: 1 }}>{c.sub}</span>
              </span>
            </button>
          )
        })}
      </nav>

      {/* 内容区 */}
      {cat === 'skill' && <SkillMarketPane />}
      {cat === 'mcp' && <McpPane />}
      {cat === 'sop' && <SopPane />}
      {cat === 'kb' &&
        (kbId ? (
          <KnowledgeDetail kbId={kbId} onBack={() => setKbId(null)} />
        ) : (
          <KnowledgeView onOpenKb={setKbId} />
        ))}
    </div>
  )
}
