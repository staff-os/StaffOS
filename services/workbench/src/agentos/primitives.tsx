// primitives.tsx — 基础组件：品牌标识、头像、徽章、按钮、浮层、弹窗
// 忠实移植自 handoff 的 components.jsx（不含左侧 Rail，见 rail.tsx）。
import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
  type RefObject,
} from 'react'
import { Icon } from './icons'
import type { IconName } from './icons'
import type { Agent } from './data'

/* ── brand mark ── */
export function Mark({ size = 26 }: { size?: number }) {
  return (
    <span
      style={{
        width: size,
        height: size,
        borderRadius: size * 0.3,
        background: 'var(--accent)',
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        flex: 'none',
      }}
    >
      <svg
        width={size * 0.62}
        height={size * 0.62}
        viewBox="0 0 24 24"
        fill="none"
        stroke="#fff"
        strokeWidth="2.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <path d="M9.5 5 4 12l5.5 7" />
        <path d="M15 7.5 12 19" opacity="0.95" />
      </svg>
    </span>
  )
}

export function Logo() {
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 9 }}>
      <Mark />
      <span style={{ display: 'flex', alignItems: 'baseline', gap: 6 }}>
        <span style={{ fontWeight: 700, fontSize: 17, letterSpacing: '-.01em' }}>StaffOS</span>
        <span
          className="mono"
          style={{
            fontSize: 10.5,
            fontWeight: 500,
            color: 'var(--ink-500)',
            border: '1px solid var(--line-2)',
            borderRadius: 5,
            padding: '1px 5px',
          }}
        >
          bench
        </span>
      </span>
    </div>
  )
}

/* ── user avatar（当前登录用户，非 Agent）── */
export function UserAvatar({
  name,
  avatarUrl,
  size = 26,
  radius,
  title,
}: {
  name: string
  avatarUrl?: string | null
  size?: number
  radius?: number
  title?: string
}) {
  const br = radius ?? size * 0.32
  return (
    <span
      title={title}
      style={{
        width: size,
        height: size,
        borderRadius: br,
        background: 'var(--accent)',
        color: '#fff',
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        flex: 'none',
        overflow: 'hidden',
        fontSize: size * 0.42,
        fontWeight: 600,
      }}
    >
      {avatarUrl ? (
        <img src={avatarUrl} alt={name} style={{ width: '100%', height: '100%', objectFit: 'cover' }} />
      ) : (
        name.slice(0, 1).toUpperCase()
      )}
    </span>
  )
}

/* ── agent avatar ── */
export function Avatar({ agent, size = 26, radius }: { agent: Agent; size?: number; radius?: number }) {
  const Glyph = Icon[agent.icon] || Icon.Agent
  const br = radius ?? size * 0.32
  if (agent.avatarUrl) {
    return (
      <img
        src={agent.avatarUrl}
        alt={agent.name}
        style={{ width: size, height: size, borderRadius: br, objectFit: 'cover', flex: 'none', display: 'block' }}
      />
    )
  }
  return (
    <span
      style={{
        width: size,
        height: size,
        borderRadius: br,
        background: agent.bg,
        color: agent.fg,
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        flex: 'none',
      }}
    >
      <Glyph size={size * 0.58} sw={1.7} />
    </span>
  )
}

type BadgeTone = 'default' | 'ok' | 'run' | 'info' | 'danger'
export function Badge({ children, tone = 'default' }: { children: ReactNode; tone?: BadgeTone }) {
  const map: Record<BadgeTone, { bg: string; fg: string; bd: string }> = {
    default: { bg: 'var(--hover)', fg: 'var(--ink-500)', bd: 'var(--line-2)' },
    ok: { bg: 'var(--ok-bg)', fg: 'var(--ok)', bd: 'transparent' },
    run: { bg: 'var(--run-bg)', fg: 'var(--run)', bd: 'transparent' },
    info: { bg: 'var(--info-bg)', fg: 'var(--info)', bd: 'transparent' },
    danger: { bg: 'var(--danger-bg)', fg: 'var(--danger)', bd: 'transparent' },
  }
  const c = map[tone] || map.default
  return (
    <span
      className="mono"
      style={{
        fontSize: 10.5,
        fontWeight: 500,
        color: c.fg,
        background: c.bg,
        border: `1px solid ${c.bd}`,
        borderRadius: 5,
        padding: '1.5px 6px',
        lineHeight: 1.4,
        whiteSpace: 'nowrap',
      }}
    >
      {children}
    </span>
  )
}

type BtnVariant = 'primary' | 'ghost' | 'subtle' | 'quiet'
type BtnSize = 'sm' | 'md' | 'lg'
export function Btn({
  children,
  variant = 'ghost',
  size = 'md',
  onClick,
  style,
  title,
  type,
  disabled,
}: {
  children: ReactNode
  variant?: BtnVariant
  size?: BtnSize
  onClick?: () => void
  style?: CSSProperties
  title?: string
  type?: 'button' | 'submit' | 'reset'
  disabled?: boolean
}) {
  const sizes: Record<BtnSize, { h: number; px: number; fs: number }> = {
    sm: { h: 30, px: 11, fs: 13 },
    md: { h: 36, px: 14, fs: 13.5 },
    lg: { h: 44, px: 18, fs: 14.5 },
  }
  const s = sizes[size]
  const variants: Record<BtnVariant, { background: string; color: string; border: string }> = {
    primary: { background: 'var(--accent)', color: '#fff', border: '1px solid var(--accent)' },
    ghost: { background: 'transparent', color: 'var(--ink-700)', border: '1px solid var(--line-2)' },
    subtle: { background: 'var(--hover)', color: 'var(--ink-700)', border: '1px solid transparent' },
    quiet: { background: 'transparent', color: 'var(--ink-600)', border: '1px solid transparent' },
  }
  const [h, setH] = useState(false)
  const v = variants[variant]
  const hover = h && !disabled
  return (
    <button
      type={type}
      title={title}
      onClick={onClick}
      disabled={disabled}
      onMouseEnter={() => setH(true)}
      onMouseLeave={() => setH(false)}
      style={{
        height: s.h,
        padding: `0 ${s.px}px`,
        fontSize: s.fs,
        fontWeight: 500,
        borderRadius: 9,
        display: 'inline-flex',
        alignItems: 'center',
        gap: 7,
        transition: 'all .14s ease',
        whiteSpace: 'nowrap',
        flex: 'none',
        filter: hover && variant === 'primary' ? 'brightness(1.15)' : 'none',
        background:
          hover && variant !== 'primary'
            ? variant === 'quiet'
              ? 'var(--hover)'
              : 'var(--active)'
            : v.background,
        color: v.color,
        border: v.border,
        cursor: disabled ? 'not-allowed' : 'pointer',
        opacity: disabled ? 0.5 : 1,
        ...style,
      }}
    >
      {children}
    </button>
  )
}

/* ── popover ── */
interface PopoverPos {
  left: number
  anchorTop: number
  anchorBottom: number
}
export function Popover({
  open,
  onClose,
  anchorRef,
  children,
  align = 'left',
  width = 240,
  offset = 8,
}: {
  open: boolean
  onClose: () => void
  anchorRef: RefObject<HTMLElement | null>
  children: ReactNode
  align?: 'left' | 'right'
  width?: number
  offset?: number
}) {
  const ref = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState<PopoverPos | null>(null)
  useLayoutEffect(() => {
    if (!open || !anchorRef.current) return
    const r = anchorRef.current.getBoundingClientRect()
    const rawLeft = align === 'right' ? r.right - width : r.left
    const left = Math.min(Math.max(8, rawLeft), window.innerWidth - width - 8)
    setPos({ left, anchorTop: r.top, anchorBottom: r.bottom })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])
  useEffect(() => {
    if (!open) return
    const h = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node) && !anchorRef.current?.contains(e.target as Node))
        onClose()
    }
    const k = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('mousedown', h)
    document.addEventListener('keydown', k)
    return () => {
      document.removeEventListener('mousedown', h)
      document.removeEventListener('keydown', k)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])
  if (!open || !pos) return null
  // 相对锚点按钮就近弹出：下方空间不足且上方更宽裕时上翻；并按可用空间限高，绝不溢出视口。
  const vh = window.innerHeight
  const below = vh - pos.anchorBottom
  const above = pos.anchorTop
  const up = below < 280 && above > below
  const maxHeight = Math.max(160, (up ? above : below) - offset - 12)
  return (
    <div
      ref={ref}
      className="ncb-pop"
      style={{
        position: 'fixed',
        left: pos.left,
        width,
        ...(up ? { bottom: vh - pos.anchorTop + offset } : { top: pos.anchorBottom + offset }),
        maxHeight,
        background: '#fff',
        border: '1px solid var(--line-2)',
        borderRadius: 12,
        boxShadow: 'var(--shadow-md)',
        zIndex: 200,
        padding: 6,
        overflowY: 'auto',
        overflowX: 'hidden',
      }}
    >
      {children}
    </div>
  )
}

export function MenuItem({
  icon,
  label,
  sub,
  active,
  right,
  onClick,
}: {
  icon?: IconName
  label: ReactNode
  sub?: ReactNode
  active?: boolean
  right?: ReactNode
  onClick?: () => void
}) {
  const Glyph = icon ? Icon[icon] || null : null
  const [h, setH] = useState(false)
  return (
    <div
      onClick={onClick}
      onMouseEnter={() => setH(true)}
      onMouseLeave={() => setH(false)}
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 10,
        padding: '8px 10px',
        borderRadius: 8,
        cursor: 'pointer',
        background: active ? 'var(--active)' : h ? 'var(--hover)' : 'transparent',
      }}
    >
      {Glyph && <Glyph size={17} style={{ color: 'var(--ink-600)', flex: 'none' }} />}
      <span style={{ flex: 1, minWidth: 0 }}>
        <div
          style={{
            fontSize: 13.5,
            fontWeight: 500,
            color: 'var(--ink-900)',
            whiteSpace: 'nowrap',
            overflow: 'hidden',
            textOverflow: 'ellipsis',
          }}
        >
          {label}
        </div>
        {sub && <div style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>{sub}</div>}
      </span>
      {right}
    </div>
  )
}

/* ── modal overlay ── */
export function Modal({
  open,
  onClose,
  children,
  width = 520,
}: {
  open: boolean
  onClose: () => void
  children: ReactNode
  width?: number
}) {
  useEffect(() => {
    if (!open) return
    const k = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', k)
    return () => document.removeEventListener('keydown', k)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])
  if (!open) return null
  return (
    <div
      className="ncb-fade"
      onMouseDown={onClose}
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 300,
        background: 'rgba(17,24,39,.28)',
        backdropFilter: 'blur(2px)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 24,
      }}
    >
      <div
        className="ncb-pop"
        onMouseDown={(e) => e.stopPropagation()}
        style={{
          width,
          maxWidth: '100%',
          maxHeight: '86vh',
          overflow: 'auto',
          background: '#fff',
          borderRadius: 16,
          boxShadow: 'var(--shadow-lg)',
          border: '1px solid var(--line-2)',
        }}
      >
        {children}
      </div>
    </div>
  )
}
