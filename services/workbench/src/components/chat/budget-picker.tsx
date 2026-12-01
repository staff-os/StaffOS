import { useEffect, useState } from 'react'
import { ChevronDown, Gauge } from 'lucide-react'
import { Popover } from '@/components/ui/popover'
import {
  budgetExhausted,
  currentSession,
  effectiveBudget,
  useWorkbenchStore,
} from '@/store/workbench'
import { cn } from '@/lib/utils'

// 千分位，跟旁边的 token 数字对齐着看
const fmt = (n: number) => n.toLocaleString('zh-CN')

// 会话 token 硬上限的设置口。与旁边三个 ResourcePicker 的差别在于它是一个数值
// 而不是一份可选清单，所以自己搭一个 Popover 而不是复用 ResourcePicker。
//
// 三条约束都由后端把关（不能事后补挂、新上限须大于已用量、移除单向），这里只
// 负责把后端的答复原样显示出来 —— 前端再复述一遍规则，两边就会各说各的。
export function BudgetPicker() {
  const applyBudget = useWorkbenchStore((s) => s.applyBudget)
  const budget = useWorkbenchStore(effectiveBudget)
  const exhausted = useWorkbenchStore(budgetExhausted)
  const used = useWorkbenchStore((s) => currentSession(s)?.budget_tokens_used ?? 0)
  const removed = useWorkbenchStore((s) => currentSession(s)?.budget_removed ?? false)
  // 已经建了会话就不能再挂预算（只能在创建时挂），此时输入框只用于「改」。
  const hasSession = useWorkbenchStore((s) => s.currentSessionId !== null)

  const [draft, setDraft] = useState('')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  // 切换会话后草稿要跟着换，否则会把上一条会话的数字带过来。
  useEffect(() => {
    setDraft(budget === null ? '' : String(budget))
    setError('')
  }, [budget])

  const locked = removed || (hasSession && budget === null)
  const summary = budget === null ? '预算' : `${fmt(used)} / ${fmt(budget)}`

  const save = async (next: number | null) => {
    setSaving(true)
    setError(await applyBudget(next) ?? '')
    setSaving(false)
  }

  const onSubmit = async () => {
    const n = Number(draft.trim())
    if (!draft.trim() || !Number.isInteger(n) || n <= 0) {
      setError('请填一个大于 0 的整数')
      return
    }
    await save(n)
  }

  return (
    <Popover
      trigger={({ open }) => (
        <span
          className={cn(
            'flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--panel)] px-2.5 py-1 text-[12.5px] text-[var(--text-1)] transition-colors hover:bg-[var(--hover)]',
            open && 'border-[var(--accent)]',
            exhausted && 'border-[var(--danger)] text-[var(--danger)]',
          )}
        >
          <Gauge
            size={14}
            className={exhausted ? 'text-[var(--danger)]' : 'text-[var(--text-2)]'}
          />
          <span className="max-w-[160px] truncate tabular-nums">{summary}</span>
          <ChevronDown size={13} className="text-[var(--text-3)]" />
        </span>
      )}
    >
      {() => (
        <div className="w-72 overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--panel)] p-3 shadow-lg">
          <p className="text-[12.5px] font-medium text-[var(--text-0)]">token 预算</p>
          <p className="mt-1 text-[11.5px] leading-relaxed text-[var(--text-3)]">
            按 input + output 计。用尽后本会话不能再开新的一轮，调高上限即恢复。
            只能在会话创建时挂上，移除后不能再加。
          </p>

          {locked ? (
            <p className="mt-3 rounded-lg border border-dashed border-[var(--border)] px-2.5 py-2 text-[12px] text-[var(--text-3)]">
              {removed
                ? '本会话的预算已移除，不能再挂回来。'
                : '本会话创建时没有挂预算，不能事后补。新建会话时可以设。'}
            </p>
          ) : (
            <>
              {budget !== null && (
                <p className="mt-2 text-[11.5px] tabular-nums text-[var(--text-3)]">
                  已用 {fmt(used)}，上限 {fmt(budget)}
                </p>
              )}
              <div className="mt-2 flex items-center gap-2">
                <input
                  type="number"
                  min={1}
                  step={1000}
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') void onSubmit()
                  }}
                  placeholder="例如 200000"
                  className="w-full rounded-lg border border-[var(--border)] bg-[var(--bg)] px-2.5 py-1.5 text-[13px] tabular-nums text-[var(--text-0)] outline-none focus:border-[var(--accent)]"
                />
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => void onSubmit()}
                  className="shrink-0 rounded-lg bg-[var(--accent)] px-3 py-1.5 text-[12.5px] text-white disabled:opacity-60"
                >
                  保存
                </button>
              </div>
              {hasSession && budget !== null && (
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => void save(null)}
                  className="mt-2 text-[12px] text-[var(--danger)] hover:underline disabled:opacity-60"
                >
                  移除预算（不可撤销）
                </button>
              )}
            </>
          )}

          {error && (
            <p className="mt-2 text-[12px] text-[var(--danger)]">{error}</p>
          )}
        </div>
      )}
    </Popover>
  )
}
