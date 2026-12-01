// controls.tsx — 知识库模块内共用的轻量表单控件。
// 工作台没有表单组件库（primitives.tsx 只提供 Btn/Modal/Badge/Popover），这里按同
// 一套 inline-style + CSS 变量的写法补齐输入类控件，避免各页面各写一套。
import type { CSSProperties, ReactNode } from 'react'
import { Icon } from '../icons'

const FIELD_BASE: CSSProperties = {
  width: '100%',
  boxSizing: 'border-box',
  border: '1px solid var(--line-2)',
  borderRadius: 9,
  padding: '0 10px',
  height: 34,
  fontSize: 13.5,
  color: 'var(--ink-900)',
  background: '#fff',
  outline: 'none',
  fontFamily: 'var(--font-sans)',
}

export function Field({
  label,
  hint,
  children,
  style,
}: {
  label?: string
  hint?: string
  children: ReactNode
  style?: CSSProperties
}) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 5, ...style }}>
      {label && (
        <span style={{ fontSize: 12.5, fontWeight: 500, color: 'var(--ink-700)' }}>{label}</span>
      )}
      {children}
      {hint && <span style={{ fontSize: 11.5, color: 'var(--ink-400)', lineHeight: 1.55 }}>{hint}</span>}
    </div>
  )
}

export function TextInput({
  value,
  onChange,
  placeholder,
  disabled,
  type = 'text',
  style,
  onEnter,
}: {
  value: string
  onChange: (v: string) => void
  placeholder?: string
  disabled?: boolean
  type?: 'text' | 'number' | 'password'
  style?: CSSProperties
  onEnter?: () => void
}) {
  return (
    <input
      type={type}
      value={value}
      disabled={disabled}
      placeholder={placeholder}
      onChange={(e) => onChange(e.target.value)}
      onKeyDown={(e) => { if (e.key === 'Enter' && onEnter) onEnter() }}
      style={{ ...FIELD_BASE, opacity: disabled ? 0.6 : 1, ...style }}
    />
  )
}

export function TextArea({
  value,
  onChange,
  placeholder,
  rows = 3,
  disabled,
  style,
}: {
  value: string
  onChange: (v: string) => void
  placeholder?: string
  rows?: number
  disabled?: boolean
  style?: CSSProperties
}) {
  return (
    <textarea
      value={value}
      rows={rows}
      disabled={disabled}
      placeholder={placeholder}
      onChange={(e) => onChange(e.target.value)}
      style={{
        ...FIELD_BASE,
        height: 'auto',
        padding: '8px 10px',
        lineHeight: 1.6,
        resize: 'vertical',
        opacity: disabled ? 0.6 : 1,
        ...style,
      }}
    />
  )
}

export function Select({
  value,
  onChange,
  options,
  disabled,
  style,
}: {
  value: string
  onChange: (v: string) => void
  options: { value: string; label: string }[]
  disabled?: boolean
  style?: CSSProperties
}) {
  return (
    <select
      value={value}
      disabled={disabled}
      onChange={(e) => onChange(e.target.value)}
      style={{ ...FIELD_BASE, cursor: disabled ? 'default' : 'pointer', opacity: disabled ? 0.6 : 1, ...style }}
    >
      {options.map((o) => (
        <option key={o.value} value={o.value}>{o.label}</option>
      ))}
    </select>
  )
}

export function Checkbox({
  checked,
  onChange,
  label,
  disabled,
}: {
  checked: boolean
  onChange: (v: boolean) => void
  label: ReactNode
  disabled?: boolean
}) {
  return (
    <label
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 9,
        padding: '6px 8px',
        borderRadius: 8,
        cursor: disabled ? 'default' : 'pointer',
        opacity: disabled ? 0.6 : 1,
        fontSize: 13,
        color: 'var(--ink-900)',
      }}
    >
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
        style={{ accentColor: 'var(--accent)', width: 15, height: 15, flex: 'none' }}
      />
      <span style={{ flex: 1, minWidth: 0 }}>{label}</span>
    </label>
  )
}

/** 开关。行为等价于 portal 的 ui/switch，样式对齐 agentEdit/skills/SkillCard 的 Switch。 */
export function Toggle({
  on,
  onClick,
  disabled,
}: {
  on: boolean
  onClick: () => void
  disabled?: boolean
}) {
  return (
    <button
      type="button"
      onClick={() => { if (!disabled) onClick() }}
      style={{
        width: 36,
        height: 20,
        flex: 'none',
        borderRadius: 999,
        border: 'none',
        padding: 2,
        cursor: disabled ? 'default' : 'pointer',
        background: on ? 'var(--accent)' : 'var(--line-2)',
        opacity: disabled ? 0.5 : 1,
        transition: 'background .15s',
        display: 'flex',
        justifyContent: on ? 'flex-end' : 'flex-start',
      }}
    >
      <span style={{ width: 16, height: 16, borderRadius: '50%', background: '#fff' }} />
    </button>
  )
}

export function Slider({
  value,
  min,
  max,
  step,
  onChange,
  disabled,
}: {
  value: number
  min: number
  max: number
  step: number
  onChange: (v: number) => void
  disabled?: boolean
}) {
  return (
    <input
      type="range"
      min={min}
      max={max}
      step={step}
      value={value}
      disabled={disabled}
      onChange={(e) => onChange(Number(e.target.value))}
      style={{ width: '100%', accentColor: 'var(--accent)', opacity: disabled ? 0.6 : 1 }}
    />
  )
}

export function Hint({ text, danger }: { text: string; danger?: boolean }) {
  return (
    <div style={{ padding: '36px 8px', textAlign: 'center', fontSize: 13, color: danger ? 'var(--danger)' : 'var(--ink-400)' }}>
      {text}
    </div>
  )
}

export function EmptyState({
  title,
  desc,
  action,
}: {
  title: string
  desc?: string
  action?: ReactNode
}) {
  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        gap: 10,
        padding: '48px 16px',
        border: '1px dashed var(--line-2)',
        borderRadius: 12,
        textAlign: 'center',
      }}
    >
      <Icon.Book size={26} style={{ color: 'var(--ink-300, var(--ink-400))' }} />
      <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink-700)' }}>{title}</div>
      {desc && <div style={{ fontSize: 12.5, color: 'var(--ink-400)', maxWidth: 420, lineHeight: 1.6 }}>{desc}</div>}
      {action}
    </div>
  )
}

/** 统一的错误条：优先展示后端 message，其次通用兜底文案。 */
export function ErrorBar({ text }: { text: string }) {
  return (
    <div
      style={{
        fontSize: 12.5,
        color: 'var(--danger)',
        background: 'rgba(220,60,60,.07)',
        border: '1px solid rgba(220,60,60,.18)',
        borderRadius: 9,
        padding: '8px 11px',
      }}
    >
      {text}
    </div>
  )
}

export function Section({
  title,
  desc,
  children,
  right,
}: {
  title: string
  desc?: string
  children: ReactNode
  right?: ReactNode
}) {
  return (
    <section style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>{title}</div>
          {desc && <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 3, lineHeight: 1.6 }}>{desc}</div>}
        </div>
        {right}
      </div>
      {children}
    </section>
  )
}

export function errMsg(e: unknown, fallback: string): string {
  return e instanceof Error && e.message ? e.message : fallback
}
