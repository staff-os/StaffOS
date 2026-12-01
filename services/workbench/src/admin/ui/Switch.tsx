// Switch.tsx — 开关组件
// 复用 views.tsx 中 Toggle 的样式模式，增加 disabled 和 size 支持。
export interface SwitchProps {
  checked: boolean
  onChange: (checked: boolean) => void
  disabled?: boolean
}

export function Switch({ checked, onChange, disabled }: SwitchProps) {
  return (
    <button
      type="button"
      onClick={() => !disabled && onChange(!checked)}
      disabled={disabled}
      style={{
        width: 40,
        height: 23,
        borderRadius: 12,
        border: 'none',
        cursor: disabled ? 'not-allowed' : 'pointer',
        flex: 'none',
        background: checked ? 'var(--accent)' : 'var(--line-2)',
        position: 'relative',
        transition: 'background .18s',
        padding: 0,
        opacity: disabled ? 0.5 : 1,
      }}
    >
      <span
        style={{
          position: 'absolute',
          top: 2.5,
          left: checked ? 20 : 2.5,
          width: 18,
          height: 18,
          borderRadius: '50%',
          background: '#fff',
          boxShadow: '0 1px 3px rgba(0,0,0,.18)',
          transition: 'left .18s',
        }}
      />
    </button>
  )
}
