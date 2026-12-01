// controls.tsx — 市场页四栏共用的小件：栏头、搜索框、分类 chip、空/错/提示条。
// 都是纯展示，状态留在各自的 Pane 里。
import type { ReactNode } from 'react'
import { Icon } from '../icons'

export function PaneHeader({ title, desc, right }: { title: string; desc: string; right?: ReactNode }) {
  return (
    <div
      style={{
        flex: 'none',
        display: 'flex',
        alignItems: 'flex-start',
        gap: 16,
        padding: '20px 22px 16px',
        borderBottom: '1px solid var(--line)',
      }}
    >
      <div style={{ flex: 1, minWidth: 0 }}>
        <h1 style={{ fontSize: 19, fontWeight: 600, letterSpacing: '-.01em', margin: 0, color: 'var(--ink-900)' }}>
          {title}
        </h1>
        <p style={{ fontSize: 12.5, color: 'var(--ink-500)', margin: '5px 0 0', lineHeight: 1.6 }}>{desc}</p>
      </div>
      {right}
    </div>
  )
}

export function SearchBox({
  value,
  onChange,
  placeholder,
}: {
  value: string
  onChange: (v: string) => void
  placeholder: string
}) {
  return (
    <div style={{ position: 'relative', width: 260, flex: 'none' }}>
      <Icon.Search size={15} style={{ position: 'absolute', left: 12, top: 11, color: 'var(--ink-400)' }} />
      <input
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        style={{
          width: '100%',
          height: 37,
          boxSizing: 'border-box',
          border: '1px solid var(--line-2)',
          borderRadius: 10,
          padding: '0 12px 0 34px',
          fontSize: 13,
          color: 'var(--ink-900)',
          outline: 'none',
          background: '#fff',
          fontFamily: 'var(--font-sans)',
        }}
      />
    </div>
  )
}

export function Chip({ label, on, onClick }: { label: string; on: boolean; onClick: () => void }) {
  return (
    <button
      onClick={onClick}
      style={{
        height: 30,
        padding: '0 14px',
        borderRadius: 16,
        border: '1px solid',
        borderColor: on ? 'var(--ink-900)' : 'var(--line-2)',
        background: on ? 'var(--ink-900)' : '#fff',
        color: on ? '#fff' : 'var(--ink-600)',
        fontSize: 12.5,
        fontWeight: 500,
        cursor: 'pointer',
        transition: 'all .14s',
      }}
    >
      {label}
    </button>
  )
}

/** 加载中 / 空列表。两种都是「这里现在没内容」，用同一块灰字，不做骨架屏。 */
export function StateBlock({ text }: { text: string }) {
  return (
    <div style={{ padding: '54px 8px', textAlign: 'center', fontSize: 13, color: 'var(--ink-400)', lineHeight: 1.8 }}>
      {text}
    </div>
  )
}

export function ErrorBar({ text }: { text: string }) {
  return (
    <div
      style={{
        margin: '0 0 14px',
        padding: '10px 13px',
        border: '1px solid transparent',
        borderRadius: 10,
        background: 'var(--danger-bg)',
        fontSize: 12.5,
        color: 'var(--danger)',
      }}
    >
      {text}
    </div>
  )
}

export function Notice({ text, onClose }: { text: string; onClose: () => void }) {
  return (
    <div
      style={{
        margin: '0 0 14px',
        padding: '10px 13px',
        display: 'flex',
        alignItems: 'center',
        gap: 10,
        border: '1px solid var(--line-2)',
        borderRadius: 10,
        background: 'var(--rail)',
        fontSize: 12.5,
        color: 'var(--ink-700)',
      }}
    >
      <span style={{ flex: 1, minWidth: 0 }}>{text}</span>
      <button
        onClick={onClose}
        style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', padding: 3, borderRadius: 6, cursor: 'pointer', display: 'flex' }}
      >
        <Icon.Close size={15} />
      </button>
    </div>
  )
}
