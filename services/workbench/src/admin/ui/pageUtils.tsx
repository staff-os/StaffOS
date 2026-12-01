// pageUtils.tsx — 管理端页面共享工具组件
import { type ReactNode, type CSSProperties } from 'react'
import { Loader2 } from 'lucide-react'

/** 页面标题栏（图标 + 标题 + 描述） */
export function PageHeader({ icon, title, description, actions }: {
  icon?: ReactNode
  title: string
  description?: string
  actions?: ReactNode
}) {
  return (
    <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 16, marginBottom: 20 }}>
      <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
        {icon}
        <div>
          <div style={{ fontSize: 18, fontWeight: 600, color: 'var(--ink-900)' }}>{title}</div>
          {description && (
            <div style={{ fontSize: 13, color: 'var(--ink-400)', marginTop: 3 }}>{description}</div>
          )}
        </div>
      </div>
      {actions && <div style={{ flex: 'none' }}>{actions}</div>}
    </div>
  )
}

/**
 * 降级说明条：这一页管的东西在统一宿主架构下不再是日常管理项。
 *
 * 智能体客居在共享宿主容器里之后，集群 / 镜像 / 规格三套管理的消费者从「N 个
 * 实例」收敛成「1 个宿主」（docs/统一宿主承载全部智能体方案.md §4）。页面留着
 * 是因为 K8s 形态和独占容器那条例外通道仍然要靠它们分流，但管理员进来第一眼
 * 该知道自己改的东西影响面有多大 —— 不说清楚的话，改完发现没生效才是更糟的
 * 体验。
 */
export function DegradedNotice({ children }: { children: ReactNode }) {
  return (
    <div style={{
      padding: '12px 14px', borderRadius: 10, marginBottom: 16,
      border: '1px solid var(--line-2)', background: 'var(--rail)',
      fontSize: 12.5, color: 'var(--ink-600)', lineHeight: 1.75,
    }}>
      {children}
    </div>
  )
}

/** 加载中状态 */
export function LoadingState({ message = '加载中...' }: { message?: string }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 8, padding: '48px 0', color: 'var(--ink-400)', fontSize: 14 }}>
      <Loader2 size={18} className="ncb-spin" style={{ animation: 'ncb-spin .9s linear infinite' }} />
      <span>{message}</span>
    </div>
  )
}

/** 页面容器 */
export function PageContainer({ children, style }: { children: ReactNode; style?: CSSProperties }) {
  return (
    <div style={{ padding: '28px 32px', ...style }}>
      {children}
    </div>
  )
}

/** 信息行（label + value 网格布局） */
export function InfoRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div style={{ display: 'grid', gridTemplateColumns: '140px 1fr', gap: '12px 0', alignItems: 'center', marginBottom: 12 }}>
      <span style={{ fontSize: 13, color: 'var(--ink-500)' }}>{label}</span>
      <span style={{ fontSize: 13.5, color: 'var(--ink-900)' }}>{children}</span>
    </div>
  )
}

/** 格式化日期 */
export function formatDate(iso: string | undefined | null): string {
  if (!iso) return '-'
  return new Date(iso).toLocaleDateString('zh-CN', {
    year: 'numeric', month: 'long', day: 'numeric',
  })
}

/** 格式化日期时间 */
export function formatDateTime(iso: string | undefined | null): string {
  if (!iso) return '-'
  const d = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}
