// Select.tsx — 下拉选择器（button-based dropdown，不用原生 <select>）
import { useState, useRef, useEffect, type CSSProperties } from 'react'
import { ChevronDown, Check } from 'lucide-react'
import { Popover } from '@/agentos/primitives'

export interface SelectOption {
  value: string
  label: string
}

export interface SelectProps {
  value: string
  onChange: (value: string) => void
  options: SelectOption[]
  placeholder?: string
  disabled?: boolean
  error?: string
  style?: CSSProperties
}

export function Select({
  value,
  onChange,
  options,
  placeholder = '请选择',
  disabled,
  error,
  style,
}: SelectProps) {
  const [open, setOpen] = useState(false)
  const btnRef = useRef<HTMLButtonElement>(null)
  const selected = options.find((o) => o.value === value)

  useEffect(() => {
    if (!open) return
    const k = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('keydown', k)
    return () => document.removeEventListener('keydown', k)
  }, [open])

  return (
    <>
      <button
        ref={btnRef}
        type="button"
        onClick={() => !disabled && setOpen(!open)}
        disabled={disabled}
        style={{
          width: '100%',
          height: 36,
          padding: '0 10px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 8,
          fontSize: 13.5,
          fontFamily: 'inherit',
          color: selected ? 'var(--ink-900)' : 'var(--ink-400)',
          background: '#fff',
          border: `1px solid ${error ? 'var(--danger)' : 'var(--line-2)'}`,
          borderRadius: 9,
          cursor: disabled ? 'not-allowed' : 'pointer',
          opacity: disabled ? 0.5 : 1,
          ...style,
        }}
      >
        <span style={{ flex: 1, textAlign: 'left', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {selected?.label ?? placeholder}
        </span>
        <ChevronDown size={16} style={{ color: 'var(--ink-400)', flex: 'none' }} />
      </button>
      <Popover open={open} onClose={() => setOpen(false)} anchorRef={btnRef} width={btnRef.current?.offsetWidth ?? 240}>
        {options.map((opt) => (
          <button
            key={opt.value}
            type="button"
            onClick={() => {
              onChange(opt.value)
              setOpen(false)
            }}
            style={{
              width: '100%',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 8,
              padding: '8px 10px',
              border: 'none',
              borderRadius: 8,
              cursor: 'pointer',
              textAlign: 'left',
              fontSize: 13.5,
              fontFamily: 'inherit',
              background: opt.value === value ? 'var(--active)' : 'transparent',
              color: 'var(--ink-900)',
            }}
            onMouseEnter={(e) => {
              if (opt.value !== value) e.currentTarget.style.background = 'var(--hover)'
            }}
            onMouseLeave={(e) => {
              if (opt.value !== value) e.currentTarget.style.background = 'transparent'
            }}
          >
            <span>{opt.label}</span>
            {opt.value === value && <Check size={15} style={{ color: 'var(--ink-600)', flex: 'none' }} />}
          </button>
        ))}
      </Popover>
    </>
  )
}
