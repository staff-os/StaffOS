// Badge.tsx — 徽章组件
// 显示状态标签（如"默认"、"已废弃"等）
import { type CSSProperties } from 'react'

type BadgeTone = 'ok' | 'danger' | 'warning' | 'info' | 'default'

export function Badge({ children, tone = 'default', style }: { children: React.ReactNode; tone?: BadgeTone; style?: CSSProperties }) {
  const toneStyles: Record<BadgeTone, CSSProperties> = {
    ok: { background: 'var(--ok-bg)', color: 'var(--ok)' },
    danger: { background: 'var(--danger-bg)', color: 'var(--danger)' },
    warning: { background: 'var(--run-bg)', color: 'var(--run)' },
    info: { background: 'var(--info-bg)', color: 'var(--info)' },
    default: { background: 'var(--hover)', color: 'var(--ink-500)' },
  }

  return (
    <span
      style={{
        fontSize: 11,
        fontWeight: 500,
        padding: '2px 7px',
        borderRadius: 5,
        ...toneStyles[tone],
        ...style,
      }}
    >
      {children}
    </span>
  )
}