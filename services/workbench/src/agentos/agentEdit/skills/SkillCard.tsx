// SkillCard.tsx — 技能卡（展示型）：字母色块 + 名称/版本 + 描述 + 右侧插槽。
// 复用于「已安装(带开关)」与「技能广场(带安装按钮)」两处，右侧内容由调用方注入。
import type { ReactNode } from 'react'

// 字母色块配色（贴合截图的彩色首字母）。按种子哈希取色，稳定可复现。
const TILES: { bg: string; fg: string }[] = [
  { bg: '#e8f3ec', fg: '#2f7d52' },
  { bg: '#fdeede', fg: '#c2772a' },
  { bg: '#fde9e9', fg: '#c54a4a' },
  { bg: '#ede9fd', fg: '#6d4ec5' },
  { bg: '#e6f0fb', fg: '#2f6dc2' },
  { bg: '#e9f6f4', fg: '#2f8d80' },
]

export function tile(seed: string): { bg: string; fg: string } {
  let h = 0
  for (let i = 0; i < seed.length; i++) h = (h * 31 + seed.charCodeAt(i)) >>> 0
  return TILES[h % TILES.length]
}

export function Switch({ on, onClick, disabled }: { on: boolean; onClick: () => void; disabled?: boolean }) {
  return (
    <button
      onClick={onClick}
      disabled={disabled}
      style={{
        width: 40,
        height: 23,
        borderRadius: 12,
        border: 'none',
        cursor: disabled ? 'default' : 'pointer',
        flex: 'none',
        opacity: disabled ? 0.55 : 1,
        background: on ? 'var(--ink-900)' : 'var(--line-2)',
        position: 'relative',
        transition: 'background .18s',
        padding: 0,
      }}
    >
      <span style={{ position: 'absolute', top: 2.5, left: on ? 20 : 2.5, width: 18, height: 18, borderRadius: '50%', background: '#fff', boxShadow: '0 1px 3px rgba(0,0,0,.25)', transition: 'left .18s' }} />
    </button>
  )
}

export function SkillCard({
  seed,
  name,
  version,
  description,
  meta,
  right,
}: {
  seed: string
  name: string
  version?: string
  description: string
  meta?: ReactNode
  right?: ReactNode
}) {
  const t = tile(seed)
  const letter = (name.trim()[0] || '?').toUpperCase()
  return (
    <div style={{ display: 'flex', alignItems: 'flex-start', gap: 13, padding: 16, border: '1px solid var(--line-2)', borderRadius: 14, background: '#fff', minWidth: 0 }}>
      <span style={{ width: 44, height: 44, borderRadius: 12, background: t.bg, color: t.fg, fontSize: 19, fontWeight: 700, display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none' }}>
        {letter}
      </span>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 9 }}>
          <span style={{ flex: 1, minWidth: 0, fontSize: 14.5, fontWeight: 600, color: 'var(--ink-900)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{name}</span>
          {version && <span className="mono" style={{ fontSize: 11, color: 'var(--ink-400)', flex: 'none' }}>{version}</span>}
        </div>
        {meta && <div style={{ marginTop: 4 }}>{meta}</div>}
        <div style={{ fontSize: 12.5, color: 'var(--ink-500)', lineHeight: 1.55, marginTop: 6, display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>
          {description || '（无描述）'}
        </div>
      </div>
      {right && <div style={{ flex: 'none', display: 'flex', alignItems: 'center' }}>{right}</div>}
    </div>
  )
}
