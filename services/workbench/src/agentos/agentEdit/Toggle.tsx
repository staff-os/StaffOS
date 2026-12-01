// Toggle.tsx — 智能体设置里那类「即时生效的开关」共用的滑块。
// 用在 SharingCard（组织内共享）与 AutoDispatchCard（参与自动路由）上。
export function Toggle({
  on,
  disabled,
  onToggle,
  label,
}: {
  on: boolean
  disabled?: boolean
  onToggle: () => void
  label: string
}) {
  return (
    <button
      role="switch"
      aria-checked={on}
      aria-label={label}
      disabled={disabled}
      onClick={onToggle}
      style={{
        flex: 'none',
        width: 42,
        height: 24,
        borderRadius: 999,
        border: '1px solid',
        borderColor: on ? 'var(--ink-900)' : 'var(--line-2)',
        background: on ? 'var(--ink-900)' : '#fff',
        padding: 0,
        cursor: disabled ? 'default' : 'pointer',
        opacity: disabled ? 0.55 : 1,
        transition: 'background .16s, border-color .16s',
        position: 'relative',
      }}
    >
      <span
        style={{
          position: 'absolute',
          top: 2,
          left: on ? 20 : 2,
          width: 18,
          height: 18,
          borderRadius: '50%',
          background: on ? '#fff' : 'var(--ink-400)',
          transition: 'left .16s, background .16s',
        }}
      />
    </button>
  )
}
