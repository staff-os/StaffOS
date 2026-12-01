// Textarea.tsx — 多行文本框
import { useState, type CSSProperties, type TextareaHTMLAttributes } from 'react'

export interface TextareaProps
  extends Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, 'onChange' | 'value' | 'style'> {
  value: string
  onChange: (value: string) => void
  placeholder?: string
  disabled?: boolean
  error?: string
  rows?: number
  style?: CSSProperties
}

export function Textarea({
  value,
  onChange,
  placeholder,
  disabled,
  error,
  rows = 4,
  style,
  ...rest
}: TextareaProps) {
  const [focused, setFocused] = useState(false)
  return (
    <textarea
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
      rows={rows}
      style={{
        width: '100%',
        padding: '8px 12px',
        fontSize: 13.5,
        fontFamily: 'inherit',
        color: 'var(--ink-900)',
        background: '#fff',
        border: `1px solid ${error ? 'var(--danger)' : focused ? 'var(--ink-400)' : 'var(--line-2)'}`,
        borderRadius: 9,
        outline: 'none',
        transition: 'border-color .14s',
        resize: 'vertical',
        cursor: disabled ? 'not-allowed' : 'text',
        opacity: disabled ? 0.5 : 1,
        ...style,
      }}
    />
  )
}
