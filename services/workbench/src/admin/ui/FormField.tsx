// FormField.tsx — 表单字段包装（label + input + error message）
import { type ReactNode } from 'react'

export interface FormFieldProps {
  label: string
  required?: boolean
  error?: string
  description?: string
  children: ReactNode
  style?: React.CSSProperties
}

export function FormField({ label, required, error, description, children, style }: FormFieldProps) {
  return (
    <div style={{ marginBottom: 16, ...style }}>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 4,
          marginBottom: 6,
        }}
      >
        <span style={{ fontSize: 13, fontWeight: 500, color: 'var(--ink-700)' }}>{label}</span>
        {required && <span style={{ color: 'var(--danger)', fontSize: 13 }}>*</span>}
      </div>
      {children}
      {description && !error && (
        <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 4, lineHeight: 1.5 }}>
          {description}
        </div>
      )}
      {error && (
        <div style={{ fontSize: 12, color: 'var(--danger)', marginTop: 4, lineHeight: 1.5 }}>
          {error}
        </div>
      )}
    </div>
  )
}
