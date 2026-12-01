import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  ArrowLeft, CalendarClock, ChevronDown, Clock, History, Loader2, Pencil, Play, Plus, Trash2,
  TriangleAlert,
} from 'lucide-react'
import { api, ApiError } from '@/lib/api'
import { useWorkbenchStore, type BindableInstance } from '@/store/workbench'
import { cn } from '@/lib/utils'

// 工作台定时任务：列表（支持按状态/智能体分组）+ 创建/编辑表单（内嵌页面）。
// 数据走 /workbench/schedules（组织成员只看到/管理自己创建的任务）。

interface WorkbenchSchedule {
  id: string
  instance_id: string
  name: string
  schedule_type: 'cron' | 'once'
  cron_expr: string | null
  run_at: string | null
  message_template: string
  is_active: boolean
  timeout_minutes: number
  /** 累计 token 上限（跨历次触发），null = 无预算 */
  budget_tokens: number | null
  budget_tokens_used: number
  consecutive_failures: number
  /** 被系统自动暂停的原因；用户自己停用的任务这里是空 */
  paused_reason: string | null
  last_run_at: string | null
  last_status: string | null
  last_error: string | null
  instance_display_name?: string | null
  instance_theme_color?: string | null
}

/** 一次触发的历史记录。last_* 只留得住最后一次，这个答得出「什么时候开始不对的」。 */
interface ScheduleRun {
  id: string
  trigger: 'schedule' | 'manual'
  status: string
  error_type: string | null
  error: string | null
  session_id: string | null
  created_at: string | null
  finished_at: string | null
}

// ── cron 构造 / 解析（重复 = 每天或按周几；间隔 = 每 N 小时）──────────

const WEEK_DAYS = [
  { value: 1, label: '一' },
  { value: 2, label: '二' },
  { value: 3, label: '三' },
  { value: 4, label: '四' },
  { value: 5, label: '五' },
  { value: 6, label: '六' },
  { value: 0, label: '日' },
]

const INTERVAL_OPTIONS = [1, 2, 3, 4, 6, 8, 12]

export function buildRepeatCron(time: string, days: number[]): string {
  const [h, m] = time.split(':').map(Number)
  const dow = days.length === 0 || days.length === 7 ? '*' : [...days].sort().join(',')
  return `${m} ${h} * * ${dow}`
}

export function buildIntervalCron(hours: number): string {
  return `0 */${hours} * * *`
}

type ParsedCron =
  | { mode: 'repeat'; time: string; days: number[] }
  | { mode: 'interval'; hours: number }
  | null

export function parseCron(expr: string): ParsedCron {
  const parts = expr.trim().split(/\s+/)
  if (parts.length < 5) return null
  const [minute, hour, dom, month, dow] = parts
  if (minute === '0' && /^\*\/\d+$/.test(hour) && dom === '*' && month === '*' && dow === '*') {
    return { mode: 'interval', hours: parseInt(hour.slice(2), 10) }
  }
  if (!/^\d+$/.test(minute) || !/^\d+$/.test(hour) || dom !== '*' || month !== '*') return null
  const time = `${hour.padStart(2, '0')}:${minute.padStart(2, '0')}`
  if (dow === '*') return { mode: 'repeat', time, days: [] }
  if (/^\d+(,\d+)*$/.test(dow)) {
    const days = [...new Set(dow.split(',').map((d) => (parseInt(d, 10) === 7 ? 0 : parseInt(d, 10))))]
    if (days.every((d) => d >= 0 && d <= 6)) return { mode: 'repeat', time, days }
  }
  return null
}

export function cronToHuman(expr: string): string {
  const parsed = parseCron(expr)
  if (!parsed) return expr
  if (parsed.mode === 'interval') return `每 ${parsed.hours} 小时`
  if (parsed.days.length === 0 || parsed.days.length === 7) return `每天 ${parsed.time}`
  const names = parsed.days
    .slice()
    .sort((a, b) => (a === 0 ? 7 : a) - (b === 0 ? 7 : b))
    .map((d) => `周${WEEK_DAYS.find((w) => w.value === d)?.label ?? d}`)
  return `${names.join('、')} ${parsed.time}`
}

// datetime-local <-> ISO：输入框用本地墙钟，提交转 ISO（UTC）。
function isoToLocalInput(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function formatFullTime(iso: string): string {
  return new Date(iso).toLocaleString('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  })
}

const STATUS_META: Record<string, { label: string; cls: string }> = {
  running: { label: '执行中', cls: 'bg-[var(--accent-soft)] text-[var(--accent-strong)]' },
  success: { label: '成功', cls: 'bg-[color-mix(in_srgb,var(--success)_12%,transparent)] text-[var(--success)]' },
  failed: { label: '失败', cls: 'bg-[color-mix(in_srgb,var(--danger)_12%,transparent)] text-[var(--danger)]' },
  timeout: { label: '超时', cls: 'bg-[color-mix(in_srgb,var(--warning)_15%,transparent)] text-[var(--warning)]' },
  offline: { label: '员工离线', cls: 'bg-[var(--hover)] text-[var(--text-2)]' },
  // 不是失败，是我们主动没让它跑（撞了累计 token 上限）。用中性色，
  // 别让人以为任务坏了。
  budget: { label: '预算已尽', cls: 'bg-[color-mix(in_srgb,var(--warning)_15%,transparent)] text-[var(--warning)]' },
}

// 失败分级的人话。后端据此决定处置（计不计失败数、要不要自动暂停），
// 界面据此让人一眼看出「这是暂时的」还是「这个任务废了」。
const ERROR_TYPE_LABEL: Record<string, string> = {
  rate_limit: '上游限流',
  resource_gone: '引用对象已删除',
  offline: '员工离线',
  timeout: '超时',
  budget: '预算已尽',
  internal: '内部错误',
}

// 分组定义：按状态分组时的展示顺序（需关注的排前面）
const STATUS_GROUPS: { key: string; label: string }[] = [
  { key: 'running', label: '执行中' },
  { key: 'failed', label: '失败' },
  { key: 'timeout', label: '超时' },
  { key: 'offline', label: '员工离线' },
  { key: 'budget', label: '预算已尽' },
  { key: 'success', label: '成功' },
  { key: '__none__', label: '未运行' },
]

type GroupMode = 'flat' | 'status' | 'agent'

type ScheduleMode = 'once' | 'repeat' | 'interval' | 'custom'

interface FormState {
  name: string
  instanceId: string
  prompt: string
  mode: ScheduleMode
  runAt: string
  time: string
  days: number[]
  intervalHours: number
  customCron: string
  timeoutMinutes: number
  /** 空串 = 不设上限 */
  budgetTokens: string
}

const DEFAULT_FORM: FormState = {
  name: '',
  instanceId: '',
  prompt: '',
  mode: 'repeat',
  runAt: '',
  time: '09:00',
  days: [1, 2, 3, 4, 5],
  intervalHours: 4,
  customCron: '',
  timeoutMinutes: 30,
  budgetTokens: '',
}

function formFromSchedule(s: WorkbenchSchedule): FormState {
  const base: FormState = {
    ...DEFAULT_FORM,
    name: s.name,
    instanceId: s.instance_id,
    prompt: s.message_template,
    timeoutMinutes: s.timeout_minutes ?? 30,
    budgetTokens: s.budget_tokens === null ? '' : String(s.budget_tokens),
  }
  if (s.schedule_type === 'once') return { ...base, mode: 'once', runAt: isoToLocalInput(s.run_at) }
  const parsed = s.cron_expr ? parseCron(s.cron_expr) : null
  if (!parsed) return { ...base, mode: 'custom', customCron: s.cron_expr ?? '' }
  if (parsed.mode === 'interval') return { ...base, mode: 'interval', intervalHours: parsed.hours }
  return { ...base, mode: 'repeat', time: parsed.time, days: parsed.days }
}

// ── 智能体下拉 ───────────────────────────────────────────

function AgentAvatar({ inst, size = 24 }: { inst: BindableInstance | undefined; size?: number }) {
  return (
    <span
      className="flex shrink-0 items-center justify-center rounded-md font-semibold text-white"
      style={{
        width: size, height: size, fontSize: size * 0.45,
        background: inst?.theme_color || 'var(--accent)',
      }}
    >
      {(inst?.display_name || inst?.name || '?').slice(0, 1).toUpperCase()}
    </span>
  )
}

function AgentSelect({
  instances, value, onChange,
}: {
  instances: BindableInstance[]
  value: string
  onChange: (id: string) => void
}) {
  const [open, setOpen] = useState(false)
  const selected = instances.find((i) => i.id === value)
  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center gap-2 rounded-lg border border-[var(--border)] bg-[var(--panel)] px-3 py-2 text-left text-[13px] text-[var(--text-0)] transition-colors hover:bg-[var(--hover)]"
      >
        {selected ? (
          <>
            <AgentAvatar inst={selected} />
            <span className="min-w-0 flex-1 truncate">{selected.display_name || selected.name}</span>
          </>
        ) : (
          <span className="flex-1 text-[var(--text-3)]">选择执行任务的智能体</span>
        )}
        <ChevronDown size={15} className="shrink-0 text-[var(--text-3)]" />
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-10" onClick={() => setOpen(false)} />
          <div className="absolute z-20 mt-1 max-h-56 w-full overflow-y-auto rounded-lg border border-[var(--border)] bg-[var(--panel)] py-1 shadow-lg">
            {instances.length === 0 && (
              <div className="px-3 py-2 text-[12.5px] text-[var(--text-3)]">暂无可用的智能体</div>
            )}
            {instances.map((inst) => (
              <button
                key={inst.id}
                type="button"
                onClick={() => {
                  onChange(inst.id)
                  setOpen(false)
                }}
                className={cn(
                  'flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] transition-colors hover:bg-[var(--hover)]',
                  inst.id === value ? 'text-[var(--accent-strong)]' : 'text-[var(--text-0)]',
                )}
              >
                <AgentAvatar inst={inst} />
                <span className="min-w-0 flex-1 truncate">{inst.display_name || inst.name}</span>
              </button>
            ))}
          </div>
        </>
      )}
    </div>
  )
}

// ── 定时任务卡片 ──────────────────────────────────────────

function ScheduleCard({
  s, inst, status, runningId, onRun, onEdit, onDelete, onToggle,
}: {
  s: WorkbenchSchedule
  inst: BindableInstance | undefined
  status: { label: string; cls: string } | null
  runningId: string | null
  onRun: (s: WorkbenchSchedule) => void
  onEdit: (s: WorkbenchSchedule) => void
  onDelete: (s: WorkbenchSchedule) => void
  onToggle: (s: WorkbenchSchedule) => void
}) {
  const [showHistory, setShowHistory] = useState(false)

  function scheduleSummary(): string {
    if (s.schedule_type === 'once') return s.run_at ? formatFullTime(s.run_at) : '单次'
    return s.cron_expr ? cronToHuman(s.cron_expr) : '重复'
  }

  return (
    <div className="group flex h-full flex-col rounded-xl border border-[var(--border)] bg-[var(--panel)] p-4 transition-shadow hover:shadow-sm">
      {/* 顶部：名称 + 类型标签 + 启用开关 */}
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <span className="truncate text-[14px] font-semibold text-[var(--text-0)]">{s.name}</span>
          <span className="shrink-0 rounded bg-[var(--hover)] px-1.5 py-0.5 text-[11px] text-[var(--text-2)]">
            {s.schedule_type === 'once' ? '单次任务' : '周期任务'}
          </span>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={s.is_active}
          title={s.is_active ? '已启用' : '已停用'}
          onClick={() => onToggle(s)}
          className={cn(
            'relative inline-flex h-5 w-9 shrink-0 rounded-full transition-colors',
            s.is_active ? 'bg-[var(--accent)]' : 'bg-[var(--border-strong)]',
          )}
        >
          <span
            className={cn(
              'pointer-events-none mt-0.5 inline-block h-4 w-4 rounded-full bg-white shadow transition-transform',
              s.is_active ? 'translate-x-[18px]' : 'translate-x-0.5',
            )}
          />
        </button>
      </div>

      {/* 提示词 */}
      <p className="mt-2 line-clamp-2 text-[12.5px] text-[var(--text-2)]">{s.message_template}</p>

      {/* 运行计划 */}
      <div className="mt-3 flex items-center gap-1.5 text-[12px] text-[var(--text-3)]">
        <Clock size={13} className="shrink-0" />
        <span>运行计划</span>
        <span className="truncate text-[var(--text-2)]">{scheduleSummary()}</span>
      </div>

      {/* 智能体 */}
      <div className="mt-1.5 flex items-center gap-1.5 text-[12px] text-[var(--text-3)]">
        <AgentAvatar inst={inst} size={14} />
        <span className="truncate">
          {s.instance_display_name || inst?.display_name || inst?.name || '未知智能体'}
        </span>
      </div>

      {/* 状态 / 失败 / 停用 徽标（存在时才显示）*/}
      {(status || s.consecutive_failures > 0 || !s.is_active) && (
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          {status && (
            <span
              className={cn('shrink-0 rounded-full px-1.5 py-0.5 text-[10.5px]', status.cls)}
              title={s.last_error || undefined}
            >
              {status.label}
            </span>
          )}
          {s.consecutive_failures > 0 && (
            <span className="flex shrink-0 items-center gap-0.5 rounded-full bg-[color-mix(in_srgb,var(--danger)_12%,transparent)] px-1.5 py-0.5 text-[10.5px] font-semibold text-[var(--danger)]">
              <TriangleAlert size={11} />
              {s.consecutive_failures}
            </span>
          )}
          {!s.is_active && (
            // 「我关的」和「系统替我关的」要分开：后者得说清为什么，否则用户
            // 只会看到任务莫名其妙不跑了。
            <span
              className={cn(
                'shrink-0 rounded-full px-1.5 py-0.5 text-[10.5px]',
                s.paused_reason
                  ? 'bg-[color-mix(in_srgb,var(--warning)_15%,transparent)] text-[var(--warning)]'
                  : 'bg-[var(--hover)] text-[var(--text-3)]',
              )}
              title={s.paused_reason || undefined}
            >
              {s.paused_reason ? '已自动暂停' : '已停用'}
            </span>
          )}
        </div>
      )}

      {!s.is_active && s.paused_reason && (
        <p className="mt-1.5 text-[11.5px] text-[var(--text-3)]">{s.paused_reason}</p>
      )}

      {/* 底部操作 */}
      <div className="mt-3 flex items-center justify-end gap-1 border-t border-[var(--border)] pt-2">
        <button
          type="button"
          title="触发历史"
          onClick={() => setShowHistory((v) => !v)}
          className={cn(
            'mr-auto flex h-7 items-center gap-1 rounded-lg px-1.5 text-[12px] transition-colors hover:bg-[var(--hover)] hover:text-[var(--text-0)]',
            showHistory ? 'text-[var(--text-0)]' : 'text-[var(--text-2)]',
          )}
        >
          <History size={14} />
          历史
        </button>
        <button
          type="button"
          title="立即运行"
          disabled={runningId === s.id}
          onClick={() => onRun(s)}
          className="flex h-7 w-7 items-center justify-center rounded-lg text-[var(--text-2)] transition-colors hover:bg-[var(--hover)] hover:text-[var(--text-0)] disabled:opacity-50"
        >
          {runningId === s.id ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />}
        </button>
        <button
          type="button"
          title="编辑"
          onClick={() => onEdit(s)}
          className="flex h-7 w-7 items-center justify-center rounded-lg text-[var(--text-2)] transition-colors hover:bg-[var(--hover)] hover:text-[var(--text-0)]"
        >
          <Pencil size={14} />
        </button>
        <button
          type="button"
          title="删除"
          onClick={() => onDelete(s)}
          className="flex h-7 w-7 items-center justify-center rounded-lg text-[var(--text-2)] transition-colors hover:bg-[color-mix(in_srgb,var(--danger)_10%,transparent)] hover:text-[var(--danger)]"
        >
          <Trash2 size={14} />
        </button>
      </div>

      {showHistory && (
        <div className="border-t border-[var(--border)] pt-1">
          <ScheduleRunHistory scheduleId={s.id} />
        </div>
      )}
    </div>
  )
}

// ── 触发历史 ─────────────────────────────────────────────

function ScheduleRunHistory({ scheduleId }: { scheduleId: string }) {
  const [runs, setRuns] = useState<ScheduleRun[] | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let alive = true
    api
      .get<ScheduleRun[]>(`/workbench/schedules/${scheduleId}/runs?limit=20`)
      .then(({ data }) => { if (alive) setRuns(data ?? []) })
      .catch(() => { if (alive) setError('历史记录加载失败') })
    return () => { alive = false }
  }, [scheduleId])

  if (error) {
    return <p className="px-1 py-2 text-[11.5px] text-[var(--text-3)]">{error}</p>
  }
  if (runs === null) {
    return (
      <p className="flex items-center gap-1.5 px-1 py-2 text-[11.5px] text-[var(--text-3)]">
        <Loader2 size={12} className="animate-spin" />
        加载中
      </p>
    )
  }
  if (runs.length === 0) {
    return <p className="px-1 py-2 text-[11.5px] text-[var(--text-3)]">还没有触发记录</p>
  }

  return (
    <ul className="flex flex-col gap-1 py-1">
      {runs.map((r) => {
        const meta = STATUS_META[r.status]
        return (
          <li key={r.id} className="flex items-center gap-2 px-1 text-[11.5px]">
            <span className="w-[104px] shrink-0 tabular-nums text-[var(--text-3)]">
              {r.created_at ? new Date(r.created_at).toLocaleString('zh-CN', {
                month: '2-digit', day: '2-digit',
                hour: '2-digit', minute: '2-digit',
              }) : '—'}
            </span>
            <span
              className={cn(
                'shrink-0 rounded-full px-1.5 py-0.5 text-[10.5px]',
                meta?.cls ?? 'bg-[var(--hover)] text-[var(--text-2)]',
              )}
            >
              {meta?.label ?? r.status}
            </span>
            {r.trigger === 'manual' && (
              <span className="shrink-0 rounded-full bg-[var(--hover)] px-1.5 py-0.5 text-[10.5px] text-[var(--text-3)]">
                手动
              </span>
            )}
            <span className="truncate text-[var(--text-3)]" title={r.error || undefined}>
              {r.error_type ? ERROR_TYPE_LABEL[r.error_type] ?? r.error_type : ''}
            </span>
          </li>
        )
      })}
    </ul>
  )
}

// ── 分组头 ───────────────────────────────────────────────

function ScheduleGroupHeader({
  label, count, accent,
}: {
  label: string
  count: number
  accent?: string
}) {
  return (
    <div className="flex items-center gap-2 px-1 pb-2">
      {accent && <span className="h-2 w-2 shrink-0 rounded-full" style={{ background: accent }} />}
      <span className="text-[13px] font-semibold text-[var(--text-1)]">{label}</span>
      <span className="text-[11px] text-[var(--text-3)]">{count}</span>
    </div>
  )
}

// ── 主视图 ───────────────────────────────────────────────

export function SchedulesView() {
  const instances = useWorkbenchStore((s) => s.availableInstances)
  const [schedules, setSchedules] = useState<WorkbenchSchedule[]>([])
  const [loading, setLoading] = useState(false)
  const [view, setView] = useState<'list' | 'form'>('list')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [form, setForm] = useState<FormState>(DEFAULT_FORM)
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [runningId, setRunningId] = useState<string | null>(null)
  const [groupMode, setGroupMode] = useState<GroupMode>('flat')

  const fetchSchedules = useCallback(async () => {
    setLoading(true)
    try {
      const res = await api.get<WorkbenchSchedule[]>('/workbench/schedules')
      setSchedules(res.data ?? [])
    } catch (e) {
      console.error('Failed to fetch schedules', e)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void fetchSchedules()
  }, [fetchSchedules])

  const patch = (p: Partial<FormState>) => setForm((f) => ({ ...f, ...p }))

  const formValid = useMemo(() => {
    if (!form.name.trim() || !form.instanceId || !form.prompt.trim()) return false
    if (form.mode === 'once') {
      return !!form.runAt && new Date(form.runAt).getTime() > Date.now()
    }
    if (form.mode === 'custom') return form.customCron.trim().split(/\s+/).length >= 5
    return true
  }, [form])

  function openCreate() {
    setEditingId(null)
    setForm({ ...DEFAULT_FORM, instanceId: instances[0]?.id ?? '' })
    setError('')
    setView('form')
  }

  function openEdit(s: WorkbenchSchedule) {
    setEditingId(s.id)
    setForm(formFromSchedule(s))
    setError('')
    setView('form')
  }

  function buildPayload() {
    const base: Record<string, unknown> = {
      name: form.name.trim(),
      message_template: form.prompt.trim(),
      timeout_minutes: form.timeoutMinutes,
      // 空串明确送 null（取消上限），不是「本次没传」—— 后端按
      // model_fields_set 判定，漏掉这个字段会保留旧上限。
      budget_tokens: form.budgetTokens.trim() ? Number(form.budgetTokens) : null,
    }
    if (form.mode === 'once') {
      return { ...base, schedule_type: 'once', run_at: new Date(form.runAt).toISOString(), cron_expr: null }
    }
    const cron =
      form.mode === 'repeat' ? buildRepeatCron(form.time, form.days)
      : form.mode === 'interval' ? buildIntervalCron(form.intervalHours)
      : form.customCron.trim()
    return { ...base, schedule_type: 'cron', cron_expr: cron, run_at: null }
  }

  async function handleSubmit() {
    if (!formValid || submitting) return
    setSubmitting(true)
    setError('')
    try {
      if (editingId) {
        await api.put(`/workbench/schedules/${editingId}`, buildPayload())
      } else {
        await api.post('/workbench/schedules', { ...buildPayload(), instance_id: form.instanceId })
      }
      setView('list')
      await fetchSchedules()
    } catch (e) {
      setError(e instanceof ApiError ? `保存失败（${e.message}）` : '保存失败，请稍后重试')
    } finally {
      setSubmitting(false)
    }
  }

  async function handleDelete(s: WorkbenchSchedule) {
    if (!window.confirm(`确定删除定时任务「${s.name}」？`)) return
    try {
      await api.delete(`/workbench/schedules/${s.id}`)
      await fetchSchedules()
    } catch (e) {
      console.error('Failed to delete schedule', e)
    }
  }

  async function handleToggle(s: WorkbenchSchedule) {
    try {
      await api.put(`/workbench/schedules/${s.id}`, { is_active: !s.is_active })
      setSchedules((list) =>
        list.map((x) => (x.id === s.id ? { ...x, is_active: !s.is_active } : x)))
    } catch (e) {
      console.error('Failed to toggle schedule', e)
    }
  }

  async function handleRunNow(s: WorkbenchSchedule) {
    setRunningId(s.id)
    try {
      await api.post(`/workbench/schedules/${s.id}/run`)
      await fetchSchedules()
    } catch (e) {
      console.error('Failed to run schedule', e)
    } finally {
      setRunningId(null)
    }
  }

  // 分组计算
  interface ScheduleGroup { key: string; label: string; items: WorkbenchSchedule[]; accent?: string }

  const groups: ScheduleGroup[] = useMemo(() => {
    if (groupMode === 'flat') return [{ key: '__all__', label: '', items: schedules }]
    if (groupMode === 'status') {
      const map: Record<string, WorkbenchSchedule[]> = {}
      for (const s of schedules) {
        const k = s.last_status || '__none__'
        if (!map[k]) map[k] = []
        map[k].push(s)
      }
      return STATUS_GROUPS
        .filter((g) => map[g.key]?.length)
        .map((g) => ({ key: g.key, label: g.label, items: map[g.key] || [] }))
    }
    // by agent
    const map: Record<string, WorkbenchSchedule[]> = {}
    for (const s of schedules) {
      if (!map[s.instance_id]) map[s.instance_id] = []
      map[s.instance_id].push(s)
    }
    return Object.entries(map)
      .map(([key, items]) => {
        const inst = instances.find((i) => i.id === key)
        return {
          key,
          label: items[0].instance_display_name || inst?.display_name || inst?.name || '未知智能体',
          items,
          accent: inst?.theme_color || undefined,
        }
      })
      .sort((a, b) => b.items.length - a.items.length)
  }, [schedules, groupMode, instances])

  const modeTabs: { key: ScheduleMode; label: string }[] = [
    { key: 'once', label: '单次' },
    { key: 'repeat', label: '重复' },
    { key: 'interval', label: '间隔' },
    ...(form.mode === 'custom' ? [{ key: 'custom' as ScheduleMode, label: '自定义' }] : []),
  ]

  const inputCls =
    'w-full rounded-lg border border-[var(--border)] bg-[var(--panel)] px-3 py-2 text-[13px] text-[var(--text-0)] placeholder:text-[var(--text-3)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)]/30'

  const groupTabs: { key: GroupMode; label: string }[] = [
    { key: 'flat', label: '全部' },
    { key: 'status', label: '按状态' },
    { key: 'agent', label: '按智能体' },
  ]

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {/* 页头 */}
      <div className="flex shrink-0 items-center justify-between border-b border-[var(--border)] px-6 py-4">
        <div className="flex items-center gap-3">
          {view === 'form' && (
            <button
              type="button"
              onClick={() => setView('list')}
              className="flex h-8 w-8 items-center justify-center rounded-lg text-[var(--text-2)] transition-colors hover:bg-[var(--hover)]"
            >
              <ArrowLeft size={18} />
            </button>
          )}
          <div>
            <h1 className="text-[18px] font-semibold text-[var(--text-0)]">
              {view === 'form' ? (editingId ? '编辑定时任务' : '创建定时任务') : '定时任务'}
            </h1>
            {view === 'list' && (
              <p className="mt-0.5 text-[12.5px] text-[var(--text-2)]">
                按设定时间自动让智能体执行任务，结果保留在工作台会话里。
              </p>
            )}
          </div>
        </div>
        {view === 'list' && (
          <button
            type="button"
            onClick={openCreate}
            className="flex shrink-0 items-center gap-1.5 rounded-lg bg-[var(--accent)] px-3.5 py-2 text-[13px] font-medium text-white transition-colors hover:bg-[var(--accent-strong)]"
          >
            <Plus size={15} />
            创建任务
          </button>
        )}
      </div>

      {/* 内容区 */}
      {view === 'list' ? (
        <div className="min-h-0 flex-1 overflow-y-auto px-6 py-4">
          {/* 分组切换 */}
          <div className="mb-4 inline-flex gap-1 rounded-lg bg-[var(--hover)] p-1">
            {groupTabs.map((t) => (
              <button
                key={t.key}
                type="button"
                onClick={() => setGroupMode(t.key)}
                className={cn(
                  'rounded-md px-3 py-1.5 text-[12.5px] font-medium transition-colors',
                  groupMode === t.key
                    ? 'bg-[var(--panel)] text-[var(--text-0)] shadow-sm'
                    : 'text-[var(--text-2)] hover:text-[var(--text-1)]',
                )}
              >
                {t.label}
              </button>
            ))}
          </div>

          {/* 列表 */}
          {loading && (
            <div className="flex justify-center py-12">
              <Loader2 size={20} className="animate-spin text-[var(--text-3)]" />
            </div>
          )}
          {!loading && schedules.length === 0 && (
            <div className="flex flex-col items-center gap-2 py-12 text-[var(--text-3)]">
              <CalendarClock size={24} />
              <span className="text-[13px]">还没有定时任务，点击右上角「创建任务」开始</span>
            </div>
          )}
          {!loading && schedules.length > 0 && (
            <div className="space-y-6">
              {groups.map((g) => (
                <div key={g.key}>
                  {g.label && (
                    <ScheduleGroupHeader label={g.label} count={g.items.length} accent={g.accent} />
                  )}
                  {/* 与智能体 / 知识库列表一致：按可用宽度自动填列，不居中 */}
                  <div className="grid grid-cols-[repeat(auto-fill,minmax(300px,1fr))] gap-3">
                    {g.items.map((s) => {
                      const inst = instances.find((i) => i.id === s.instance_id)
                      const status = s.last_status ? STATUS_META[s.last_status] : null
                      return (
                        <ScheduleCard
                          key={s.id}
                          s={s}
                          inst={inst}
                          status={status}
                          runningId={runningId}
                          onRun={handleRunNow}
                          onEdit={openEdit}
                          onDelete={handleDelete}
                          onToggle={handleToggle}
                        />
                      )
                    })}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      ) : (
        /* 表单 */
        <div className="min-h-0 flex-1 overflow-y-auto">
          <div className="mx-auto max-w-xl space-y-5 px-6 py-6">
            <div>
              <label className="mb-1.5 block text-[12.5px] text-[var(--text-2)]">名称</label>
              <input
                value={form.name}
                onChange={(e) => patch({ name: e.target.value })}
                placeholder="描述你的任务"
                className={inputCls}
              />
            </div>

            <div>
              <label className="mb-1.5 block text-[12.5px] text-[var(--text-2)]">智能体</label>
              {editingId ? (
                <div className="flex items-center gap-2 rounded-lg border border-[var(--border)] bg-[var(--panel-2)] px-3 py-2 text-[13px] text-[var(--text-1)]">
                  <AgentAvatar inst={instances.find((i) => i.id === form.instanceId)} />
                  <span className="truncate">
                    {instances.find((i) => i.id === form.instanceId)?.display_name
                      || instances.find((i) => i.id === form.instanceId)?.name
                      || '未知智能体'}
                  </span>
                  <span className="ml-auto shrink-0 text-[11.5px] text-[var(--text-3)]">创建后不可更换</span>
                </div>
              ) : (
                <AgentSelect
                  instances={instances}
                  value={form.instanceId}
                  onChange={(id) => patch({ instanceId: id })}
                />
              )}
            </div>

            <div>
              <label className="mb-1.5 block text-[12.5px] text-[var(--text-2)]">提示词</label>
              <textarea
                value={form.prompt}
                onChange={(e) => patch({ prompt: e.target.value })}
                rows={3}
                placeholder="让智能体帮你做什么"
                className={cn(inputCls, 'resize-none')}
              />
              <p className="mt-1 text-[11.5px] text-[var(--text-3)]">
                任务触发时会新建一个工作台会话，把提示词发给智能体执行。
              </p>
            </div>

            <div>
              <label className="mb-1.5 block text-[12.5px] text-[var(--text-2)]">调度</label>
              <div className="mb-3 inline-flex gap-1 rounded-lg bg-[var(--hover)] p-1">
                {modeTabs.map((m) => (
                  <button
                    key={m.key}
                    type="button"
                    onClick={() => patch({ mode: m.key })}
                    className={cn(
                      'rounded-md px-3 py-1.5 text-[12.5px] font-medium transition-colors',
                      form.mode === m.key
                        ? 'bg-[var(--panel)] text-[var(--text-0)] shadow-sm'
                        : 'text-[var(--text-2)] hover:text-[var(--text-1)]',
                    )}
                  >
                    {m.label}
                  </button>
                ))}
              </div>

              <div className="rounded-lg border border-[var(--border)] bg-[var(--panel-2)] p-3.5">
                {form.mode === 'once' && (
                  <input
                    type="datetime-local"
                    value={form.runAt}
                    onChange={(e) => patch({ runAt: e.target.value })}
                    className={inputCls}
                  />
                )}

                {form.mode === 'repeat' && (
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <input
                      type="time"
                      value={form.time}
                      onChange={(e) => patch({ time: e.target.value })}
                      className={cn(inputCls, 'w-32 font-mono')}
                    />
                    <div className="flex gap-1.5">
                      {WEEK_DAYS.map((d) => {
                        const active = form.days.includes(d.value)
                        return (
                          <button
                            key={d.value}
                            type="button"
                            onClick={() =>
                              patch({
                                days: active
                                  ? form.days.filter((x) => x !== d.value)
                                  : [...form.days, d.value],
                              })
                            }
                            className={cn(
                              'flex h-8 w-8 items-center justify-center rounded-full text-[12.5px] transition-colors',
                              active
                                ? 'bg-[var(--accent)] font-medium text-white'
                                : 'text-[var(--text-2)] hover:bg-[var(--hover)]',
                            )}
                          >
                            {d.label}
                          </button>
                        )
                      })}
                    </div>
                  </div>
                )}

                {form.mode === 'interval' && (
                  <div className="flex items-center gap-2 text-[13px] text-[var(--text-1)]">
                    <span>每</span>
                    <select
                      value={form.intervalHours}
                      onChange={(e) => patch({ intervalHours: Number(e.target.value) })}
                      className="rounded-lg border border-[var(--border)] bg-[var(--panel)] px-2 py-1.5 text-[13px] text-[var(--text-0)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)]/30"
                    >
                      {(INTERVAL_OPTIONS.includes(form.intervalHours)
                        ? INTERVAL_OPTIONS
                        : [...INTERVAL_OPTIONS, form.intervalHours].sort((a, b) => a - b)
                      ).map((n) => (
                        <option key={n} value={n}>{n}</option>
                      ))}
                    </select>
                    <span>小时执行一次</span>
                  </div>
                )}

                {form.mode === 'custom' && (
                  <input
                    value={form.customCron}
                    onChange={(e) => patch({ customCron: e.target.value })}
                    placeholder="cron 表达式，如 0 9 * * 1-5"
                    className={cn(inputCls, 'font-mono')}
                  />
                )}

                <p className="mt-2.5 text-[11.5px] text-[var(--text-3)]">
                  {form.mode === 'repeat' && form.days.length === 0
                    ? '未选择星期时每天执行。'
                    : null}
                  {form.mode !== 'once' ? '按平台服务器时区计算。' : '到点执行一次后自动停用。'}
                </p>
              </div>
            </div>

            <div className="flex flex-wrap gap-6">
              <div>
                <label className="mb-1.5 block text-[12.5px] text-[var(--text-2)]">超时（分钟）</label>
                <input
                  type="number"
                  min={5}
                  max={720}
                  value={form.timeoutMinutes}
                  onChange={(e) => patch({ timeoutMinutes: Number(e.target.value) || 30 })}
                  className={cn(inputCls, 'w-32')}
                />
                <p className="mt-1.5 text-[11.5px] text-[var(--text-3)]">单次运行的墙钟上限。</p>
              </div>
              <div>
                <label className="mb-1.5 block text-[12.5px] text-[var(--text-2)]">
                  累计 token 上限
                </label>
                <input
                  type="number"
                  min={1}
                  step={10000}
                  value={form.budgetTokens}
                  onChange={(e) => patch({ budgetTokens: e.target.value })}
                  placeholder="不限"
                  className={cn(inputCls, 'w-40')}
                />
                <p className="mt-1.5 text-[11.5px] text-[var(--text-3)]">
                  历次触发累计，不是单次。用尽后暂停触发，调高后自动恢复。
                </p>
              </div>
            </div>

            {error && <p className="text-[12.5px] text-[var(--danger)]">{error}</p>}

            <div className="flex items-center justify-end gap-2 border-t border-[var(--border)] pt-4">
              <button
                type="button"
                onClick={() => setView('list')}
                className="rounded-lg border border-[var(--border)] px-4 py-2 text-[13px] text-[var(--text-1)] transition-colors hover:bg-[var(--hover)]"
              >
                取消
              </button>
              <button
                type="button"
                disabled={!formValid || submitting}
                onClick={() => void handleSubmit()}
                className="flex items-center gap-1.5 rounded-lg bg-[var(--text-0)] px-5 py-2 text-[13px] font-medium text-white transition-colors hover:opacity-90 disabled:opacity-40"
              >
                {submitting && <Loader2 size={13} className="animate-spin" />}
                {editingId ? '保存' : '创建'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
