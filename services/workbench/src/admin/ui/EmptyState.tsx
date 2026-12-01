// EmptyState.tsx — 空状态提示（图标 + 标题 + 描述 + 可选操作按钮）
import { type ReactNode } from 'react'
import { type LucideIcon } from 'lucide-react'

export interface EmptyStateProps {
  icon?: LucideIcon
  title: string
  description?: string
  action?: ReactNode
}

export function EmptyState({ icon: Icon, title, description, action }: EmptyStateProps) {
  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '48px 24px',
        gap: 12,
      }}
    >
      {Icon && (
        <div
          style={{
            width: 52,
            height: 52,
            borderRadius: 14,
            background: 'var(--hover)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
          }}
        >
          <Icon size={24} style={{ color: 'var(--ink-400)' }} />
        </div>
      )}
      <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink-700)' }}>{title}</div>
      {description && (
        <div style={{ fontSize: 13, color: 'var(--ink-400)', textAlign: 'center', maxWidth: 360 }}>
          {description}
        </div>
      )}
      {action && <div style={{ marginTop: 4 }}>{action}</div>}
    </div>
  )
}
