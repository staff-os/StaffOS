import { useMemo, useState } from 'react'
import { Check, ChevronDown, Search, type LucideIcon } from 'lucide-react'
import { Popover } from '@/components/ui/popover'
import { cn } from '@/lib/utils'

export interface ResourceOption {
  value: string
  label: string
  description?: string
}

// Single/multi resource selector (model / skills / knowledge bases). Mirrors
// the portal's ResourcePickerPopover behaviour: searchable list, chip trigger
// showing the current selection.
export function ResourcePicker({
  icon: Icon,
  label,
  mode,
  options,
  selected,
  onChange,
  searchPlaceholder = '搜索…',
  emptyText = '暂无可选项',
}: {
  icon: LucideIcon
  label: string
  mode: 'single' | 'multi'
  options: ResourceOption[]
  selected: string[]
  onChange: (next: string[]) => void
  searchPlaceholder?: string
  emptyText?: string
}) {
  const [q, setQ] = useState('')
  const filtered = useMemo(() => {
    const k = q.trim().toLowerCase()
    if (!k) return options
    return options.filter(
      (o) => o.label.toLowerCase().includes(k) || o.value.toLowerCase().includes(k),
    )
  }, [q, options])

  const selectedSet = new Set(selected)
  const summary =
    mode === 'single'
      ? options.find((o) => o.value === selected[0])?.label ?? label
      : selected.length > 0
        ? `${label} · ${selected.length}`
        : label

  const toggle = (value: string) => {
    if (mode === 'single') {
      onChange([value])
    } else {
      onChange(selectedSet.has(value) ? selected.filter((x) => x !== value) : [...selected, value])
    }
  }

  return (
    <Popover
      trigger={({ open }) => (
        <span
          className={cn(
            'flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--panel)] px-2.5 py-1 text-[12.5px] text-[var(--text-1)] transition-colors hover:bg-[var(--hover)]',
            open && 'border-[var(--accent)]',
          )}
        >
          <Icon size={14} className="text-[var(--text-2)]" />
          <span className="max-w-[160px] truncate">{summary}</span>
          <ChevronDown size={13} className="text-[var(--text-3)]" />
        </span>
      )}
    >
      {() => (
        <div className="w-64 overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--panel)] shadow-lg">
          <div className="flex items-center gap-2 border-b border-[var(--border)] px-2.5 py-1.5">
            <Search size={13} className="text-[var(--text-3)]" />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder={searchPlaceholder}
              className="w-full bg-transparent text-[13px] text-[var(--text-0)] outline-none placeholder:text-[var(--text-3)]"
            />
          </div>
          <div className="max-h-64 overflow-y-auto py-1">
            {filtered.length === 0 && (
              <div className="px-3 py-4 text-center text-[12.5px] text-[var(--text-3)]">
                {emptyText}
              </div>
            )}
            {filtered.map((o) => {
              const active = selectedSet.has(o.value)
              return (
                <button
                  key={o.value}
                  type="button"
                  onClick={() => toggle(o.value)}
                  className="flex w-full items-start gap-2 px-3 py-1.5 text-left hover:bg-[var(--hover)]"
                >
                  <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center">
                    {active && <Check size={14} className="text-[var(--accent)]" />}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[13px] text-[var(--text-0)]">{o.label}</span>
                    {o.description && (
                      <span className="block truncate text-[11.5px] text-[var(--text-3)]">
                        {o.description}
                      </span>
                    )}
                  </span>
                </button>
              )
            })}
          </div>
        </div>
      )}
    </Popover>
  )
}
