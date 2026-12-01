import { X } from 'lucide-react'
import { useWorkbenchStore } from '@/store/workbench'

// AI-employee selector for starting a new conversation. Mirrors the portal's
// AIEmployeeModal: pick an available instance, start a pending conversation.
export function EmployeePicker({
  open,
  onClose,
  onPick,
}: {
  open: boolean
  onClose: () => void
  onPick: (instanceId: string) => void
}) {
  const instances = useWorkbenchStore((s) => s.availableInstances)
  if (!open) return null

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4"
      onClick={onClose}
    >
      <div
        className="flex max-h-[80vh] w-[560px] max-w-full flex-col overflow-hidden rounded-2xl border border-[var(--border)] bg-[var(--panel)] shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex h-12 shrink-0 items-center justify-between border-b border-[var(--border)] px-4">
          <span className="text-[14px] font-semibold text-[var(--text-0)]">选择 AI 员工</span>
          <button
            type="button"
            onClick={onClose}
            className="flex h-8 w-8 items-center justify-center rounded-lg text-[var(--text-2)] hover:bg-[var(--hover)]"
          >
            <X size={17} />
          </button>
        </div>
        <div className="grid grid-cols-2 gap-3 overflow-y-auto p-4">
          {instances.length === 0 && (
            <div className="col-span-2 py-12 text-center text-[13px] text-[var(--text-3)]">
              暂无可用的 AI 员工
            </div>
          )}
          {instances.map((inst) => (
            <button
              key={inst.id}
              type="button"
              onClick={() => onPick(inst.id)}
              className="flex items-start gap-3 rounded-xl border border-[var(--border)] bg-[var(--panel)] p-3 text-left transition-colors hover:border-[var(--accent)] hover:bg-[var(--hover)]"
            >
              <span
                className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-[14px] font-semibold text-white"
                style={{ background: inst.theme_color || 'var(--accent)' }}
              >
                {(inst.display_name || inst.name || '?').slice(0, 1).toUpperCase()}
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate text-[14px] font-medium text-[var(--text-0)]">
                  {inst.display_name || inst.name}
                </span>
                {inst.description && (
                  <span className="mt-0.5 line-clamp-2 block text-[12px] text-[var(--text-3)]">
                    {inst.description}
                  </span>
                )}
              </span>
            </button>
          ))}
        </div>
      </div>
    </div>
  )
}
