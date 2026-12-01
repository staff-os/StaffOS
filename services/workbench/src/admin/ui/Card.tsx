// Card.tsx — 卡片容器
import { type ReactNode, type CSSProperties } from 'react'

export interface CardProps {
  title?: string
  description?: string
  children: ReactNode
  actions?: ReactNode
  style?: CSSProperties
}

export function Card({ title, description, children, actions, style }: CardProps) {
  return (
    <div
      style={{
        background: '#fff',
        border: '1px solid var(--line-2)',
        borderRadius: 12,
        overflow: 'hidden',
        ...style,
      }}
    >
      {(title || actions) && (
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 12,
            padding: '14px 18px',
            borderBottom: '1px solid var(--line)',
          }}
        >
          <div style={{ flex: 1, minWidth: 0 }}>
            {title && (
              <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink-900)' }}>{title}</div>
            )}
            {description && (
              <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: title ? 3 : 0 }}>
                {description}
              </div>
            )}
          </div>
          {actions && <div style={{ flex: 'none', display: 'flex', gap: 8 }}>{actions}</div>}
        </div>
      )}
      <div style={{ padding: 18 }}>{children}</div>
    </div>
  )
}
