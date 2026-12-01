// 对话内的任务卡片。折叠时是一行状态摘要，展开后补上目标与验收标准。
//
// 数据来自两处：事件流里的 RunTask 只带精简字段（id/seq/title/status），
// 够画折叠态；验收标准等长字段不进事件（qwenpaw 的工具结果 8000 字符会被截断，
// 信封必须小），所以首次展开时才按 id 拉全量。
import { useState } from 'react'
import { ChevronRight, Square, SquareCheckBig } from 'lucide-react'
import { useWorkbenchStore } from '@/store/workbench'
import { useTasksStore } from '@/store/tasks'
import type { RunTask } from '@/store/agentRun'
import { cn } from '@/lib/utils'
import { TaskStatusBadge, TaskStatusIcon } from '@/components/tasks/task-status'

export function TaskCard({ task }: { task: RunTask }) {
  const [open, setOpen] = useState(false)
  const workspaceId = useWorkbenchStore((s) => s.workspaceId)
  const detail = useTasksStore((s) => s.byId[task.id])
  const fetchOne = useTasksStore((s) => s.fetchOne)
  const loading = useTasksStore((s) => s.loading.has(task.id))

  // 面板已拉过全量时以 detail 为准，它比 run 内快照新（可能有人工在黑板改过）。
  const status = detail?.status ?? task.status
  const seq = detail?.seq ?? task.seq
  const title = detail?.title ?? task.title
  const criteria = detail?.acceptance_criteria ?? []

  function toggle() {
    const next = !open
    setOpen(next)
    if (next && !detail && workspaceId) void fetchOne(workspaceId, task.id)
  }

  return (
    <div className="overflow-hidden rounded-lg border border-[var(--border)] bg-[var(--panel)]">
      <button
        type="button"
        onClick={toggle}
        className="flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-[var(--hover)]"
      >
        <TaskStatusIcon status={status} />
        {seq != null && (
          <span className="shrink-0 font-mono text-[11px] tabular-nums text-[var(--text-3)]">
            #{seq}
          </span>
        )}
        <span className="min-w-0 flex-1 truncate text-[13px] text-[var(--text-0)]">{title}</span>
        {/* changed 里只有 status 时不提示——状态徽章自己已经把变化说清楚了。 */}
        {task.changed && task.changed.some((f) => f !== 'status') && (
          <span className="shrink-0 rounded bg-[var(--panel-2)] px-1.5 py-0.5 text-[10px] leading-none text-[var(--text-3)]">
            Updated
          </span>
        )}
        <TaskStatusBadge status={status} />
        <ChevronRight
          size={14}
          className={cn('shrink-0 text-[var(--text-3)] transition-transform', open && 'rotate-90')}
        />
      </button>

      {open && (
        <div className="space-y-3 border-t border-[var(--border)] px-3 py-2.5">
          {loading && !detail ? (
            <div className="text-[12px] text-[var(--text-3)]">加载中…</div>
          ) : (
            <>
              {detail?.description && (
                <Section label="Objective">
                  <p className="whitespace-pre-wrap text-[12.5px] leading-[1.6] text-[var(--text-1)]">
                    {detail.description}
                  </p>
                </Section>
              )}
              {criteria.length > 0 && (
                <Section label="Acceptance Criteria">
                  <ul className="space-y-1">
                    {criteria.map((c, i) => (
                      <li key={i} className="flex items-start gap-2 text-[12.5px] leading-[1.6]">
                        {/* 只读：勾选权归独立 grader，人工改判走任务面板。 */}
                        {c.done ? (
                          <SquareCheckBig size={14} className="mt-[3px] shrink-0 text-[var(--success)]" />
                        ) : (
                          <Square size={14} className="mt-[3px] shrink-0 text-[var(--text-3)]" />
                        )}
                        <div className="min-w-0 flex-1">
                          <span className={cn(c.done ? 'text-[var(--text-2)] line-through' : 'text-[var(--text-1)]')}>
                            {c.text}
                          </span>
                          {/* 光有一个勾，看不出是谁打的、凭什么。没有署名就是人工打的，
                              不加解释——只有机器判过的才需要交代来源。 */}
                          {c.judged_by && (
                            <div className="mt-0.5 flex items-start gap-1 text-[11.5px] leading-[1.5] text-[var(--text-3)]">
                              <span className="shrink-0 rounded bg-[var(--panel-2)] px-1 py-px text-[10px] leading-[1.4]">
                                {judgeLabel(c.judged_by)}
                              </span>
                              <span className="min-w-0 whitespace-pre-wrap">
                                {c.reason || (c.done ? '判定通过' : '判定未通过')}
                              </span>
                            </div>
                          )}
                        </div>
                      </li>
                    ))}
                  </ul>
                </Section>
              )}
              {detail?.blocker_reason && (
                <Section label="受阻原因">
                  <p className="text-[12.5px] leading-[1.6] text-[var(--warning)]">
                    {detail.blocker_reason}
                  </p>
                </Section>
              )}
              {!detail?.description && criteria.length === 0 && !detail?.blocker_reason && !loading && (
                <div className="text-[12px] text-[var(--text-3)]">暂无更多信息</div>
              )}
            </>
          )}
        </div>
      )}
    </div>
  )
}

/** 判定方的显示名。后端目前只写 'grader'，别的取值原样露出而不是吞掉。 */
function judgeLabel(judgedBy: string) {
  return judgedBy === 'grader' ? '独立判定' : judgedBy
}

function Section({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="mb-1 text-[10px] uppercase tracking-wider text-[var(--text-3)]">{label}</div>
      {children}
    </div>
  )
}
