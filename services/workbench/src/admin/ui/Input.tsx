// Input.tsx — 文本输入框
// 沿用 Workbench inline style + CSS variable 模式。
import { useState, type CSSProperties, type InputHTMLAttributes } from 'react'

export interface InputProps
  extends Omit<InputHTMLAttributes<HTMLInputElement>, 'onChange' | 'value' | 'style'> {
  value: string
  onChange: (value: string) => void
  placeholder?: string
  disabled?: boolean
  error?: string
  style?: CSSProperties
}

export function Input({
  value,
  onChange,
  placeholder,
  disabled,
  error,
  style,
  ...rest
}: InputProps) {
  const [focused, setFocused] = useState(false)
  return (
    <input
      {...rest}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      onFocus={(e) => {
        setFocused(true)
        rest.onFocus?.(e)
      }}
      onBlur={(e) => {
        setFocused(false)
        rest.onBlur?.(e)
      }}
      placeholder={placeholder}
      disabled={disabled}
      style={{
        width: '100%',
        height: 36,
        padding: '0 12px',
        fontSize: 13.5,
        fontFamily: 'inherit',
        color: 'var(--ink-900)',
        background: '#fff',
        border: `1px solid ${error ? 'var(--danger)' : focused ? 'var(--ink-400)' : 'var(--line-2)'}`,
        borderRadius: 9,
        outline: 'none',
        transition: 'border-color .14s',
        cursor: disabled ? 'not-allowed' : 'text',
        opacity: disabled ? 0.5 : 1,
        ...style,
      }}
    />
  )
}
