// Checkbox.tsx — 复选框
import { Check } from 'lucide-react'

export interface CheckboxProps {
  checked: boolean
  onChange: (checked: boolean) => void
  disabled?: boolean
  label?: string
}

export function Checkbox({ checked, onChange, disabled, label }: CheckboxProps) {
  return (
    <label
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 8,
        cursor: disabled ? 'not-allowed' : 'pointer',
        opacity: disabled ? 0.5 : 1,
      }}
    >
      <button
        type="button"
        onClick={() => !disabled && onChange(!checked)}
        disabled={disabled}
        style={{
          width: 18,
          height: 18,
          borderRadius: 5,
          border: `1.5px solid ${checked ? 'var(--accent)' : 'var(--ink-300)'}`,
          background: checked ? 'var(--accent)' : '#fff',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          cursor: disabled ? 'not-allowed' : 'pointer',
          padding: 0,
          flex: 'none',
          transition: 'all .14s',
        }}
      >
        {checked && <Check size={13} strokeWidth={3} color="#fff" />}
      </button>
      {label && (
        <span style={{ fontSize: 13.5, color: 'var(--ink-700)' }}>{label}</span>
      )}
    </label>
  )
}
