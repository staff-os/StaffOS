// Toast.tsx — 轻量 toast 提示（全局 store + 渲染器）
// 使用 Zustand 管理队列，渲染器挂在 AdminApp 内。
import { create } from 'zustand'
import { useEffect, type CSSProperties } from 'react'
import { CheckCircle2, XCircle, Info, AlertTriangle, X } from 'lucide-react'

type ToastTone = 'success' | 'error' | 'info' | 'warning'

export interface ToastItem {
  id: string
  tone: ToastTone
  message: string
  duration: number
}

interface ToastStore {
  toasts: ToastItem[]
  show: (tone: ToastTone, message: string, duration?: number) => void
  remove: (id: string) => void
}

export const useToastStore = create<ToastStore>((set, get) => ({
  toasts: [],
  show: (tone, message, duration = 3000) => {
    const id = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`
    set((s) => ({ toasts: [...s.toasts, { id, tone, message, duration }] }))
    setTimeout(() => get().remove(id), duration)
  },
  remove: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
}))

/** 便捷方法，无需 useToastStore hook */
export const toast = {
  success: (msg: string) => useToastStore.getState().show('success', msg),
  error: (msg: string) => useToastStore.getState().show('error', msg),
  info: (msg: string) => useToastStore.getState().show('info', msg),
  warning: (msg: string) => useToastStore.getState().show('warning', msg),
}

const toneConfig: Record<ToastTone, { icon: typeof CheckCircle2; color: string; bg: string }> = {
  success: { icon: CheckCircle2, color: 'var(--ok)', bg: 'var(--ok-bg)' },
  error: { icon: XCircle, color: 'var(--danger)', bg: 'var(--danger-bg)' },
  info: { icon: Info, color: 'var(--info)', bg: 'var(--info-bg)' },
  warning: { icon: AlertTriangle, color: 'var(--run)', bg: 'var(--run-bg)' },
}

export function ToastContainer() {
  const toasts = useToastStore((s) => s.toasts)
  const remove = useToastStore((s) => s.remove)

  const containerStyle: CSSProperties = {
    position: 'fixed',
    top: 20,
    right: 20,
    zIndex: 500,
    display: 'flex',
    flexDirection: 'column',
    gap: 10,
    pointerEvents: 'none',
  }

  return (
    <div style={containerStyle}>
      {toasts.map((t) => (
        <ToastRow key={t.id} toast={t} onClose={() => remove(t.id)} />
      ))}
    </div>
  )
}

function ToastRow({ toast: item, onClose }: { toast: ToastItem; onClose: () => void }) {
  const cfg = toneConfig[item.tone]
  const Icon = cfg.icon

  useEffect(() => {
    // 确保 CSS 动画能触发
  }, [])

  return (
    <div
      className="ncb-pop"
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 10,
        padding: '10px 14px',
        background: '#fff',
        border: '1px solid var(--line-2)',
        borderRadius: 10,
        boxShadow: 'var(--shadow-md)',
        minWidth: 280,
        maxWidth: 420,
        pointerEvents: 'auto',
      }}
    >
      <div
        style={{
          width: 28,
          height: 28,
          borderRadius: 7,
          background: cfg.bg,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          flex: 'none',
        }}
      >
        <Icon size={16} style={{ color: cfg.color }} />
      </div>
      <span style={{ flex: 1, fontSize: 13.5, color: 'var(--ink-900)', lineHeight: 1.5 }}>
        {item.message}
      </span>
      <button
        type="button"
        onClick={onClose}
        style={{
          border: 'none',
          background: 'transparent',
          cursor: 'pointer',
          padding: 4,
          display: 'flex',
          alignItems: 'center',
          color: 'var(--ink-400)',
        }}
      >
        <X size={15} />
      </button>
    </div>
  )
}
