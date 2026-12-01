// 右侧任务面板：当前会话的全部任务，按状态分组。
//
// 与对话内联卡片的分工：卡片只认某一轮 run 的事件流（历史消息要停在当时的样子），
// 这里认工作区的最新真相——定时任务、其它 agent、人工在黑板页的改动都要进来。
import { useMemo } from 'react'
import { Archive, X } from 'lucide-react'
import { useWorkbenchStore } from '@/store/workbench'
import { TASK_GROUPS, useTasksStore, type TaskDetail } from '@/store/tasks'
import type { TaskStatus } from '@/lib/agent-events'
import { cn } from '@/lib/utils'
import { TaskStatusIcon, taskStatusLabel } from './task-status'

/** 未完成任务数，用于顶栏角标。 */
export function useUnfinishedTaskCount(): number {
  const byId = useTasksStore((s) => s.byId)
  return useMemo(
    () => Object.values(byId).filter(
      (t) => t.status === 'pending' || t.status === 'in_progress' || t.status === 'blocked',
    ).length,
    [byId],
  )
}

export function TasksDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  const byId = useTasksStore((s) => s.byId)
  const groups = useMemo(() => {
    const all = Object.values(byId)
    return TASK_GROUPS
      .map((g) => ({
        ...g,
        // seq 升序：agent 是按执行顺序编号的，倒序读起来是反的。
        items: all.filter((t) => t.status === g.status)
          .sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0)),
      }))
      .filter((g) => g.items.length > 0)
  }, [byId])

  return (
    <>
      {open && <div className="fixed inset-0 z-40 bg-black/20" onClick={onClose} />}
      <div
        className={cn(
          'fixed right-0 top-0 z-50 flex h-full w-[420px] max-w-[90vw] flex-col border-l border-[var(--border)] bg-[var(--panel)] shadow-xl transition-transform duration-300',
          open ? 'translate-x-0' : 'translate-x-full',
        )}
      >
        <div className="flex h-12 shrink-0 items-center justify-between border-b border-[var(--border)] px-4">
          <span className="text-[14px] font-semibold text-[var(--text-0)]">任务</span>
          <button
            type="button"
            onClick={onClose}
            className="flex h-8 w-8 items-center justify-center rounded-lg text-[var(--text-2)] hover:bg-[var(--hover)]"
          >
            <X size={17} />
          </button>
        </div>
        <div className="flex-1 space-y-4 overflow-y-auto p-4">
          {groups.length === 0 ? (
            <div className="py-16 text-center text-[13px] text-[var(--text-3)]">暂无任务</div>
          ) : (
            groups.map((g) => (
              <div key={g.status}>
                <div className="mb-1.5 flex items-center gap-2 text-[10px] uppercase tracking-wider text-[var(--text-3)]">
                  <span>{g.label}</span>
                  <span className="font-mono tabular-nums">{g.items.length}</span>
                </div>
                <div className="space-y-1.5">
                  {g.items.map((t) => <TaskRow key={t.id} task={t} />)}
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </>
  )
}

/** 人工可切到的状态。archived 不在其中——归档走单独的按钮。 */
const MANUAL_STATUSES: TaskStatus[] = ['pending', 'in_progress', 'done', 'blocked', 'failed']

function TaskRow({ task }: { task: TaskDetail }) {
  const workspaceId = useWorkbenchStore((s) => s.workspaceId)
  const updateStatus = useTasksStore((s) => s.updateStatus)
  const archive = useTasksStore((s) => s.archive)
  const done = task.acceptance_criteria.filter((c) => c.done).length

  return (
    <div className="rounded-lg border border-[var(--border)] bg-[var(--panel-2)] px-3 py-2">
      <div className="flex items-center gap-2">
        <TaskStatusIcon status={task.status} />
        {task.seq != null && (
          <span className="shrink-0 font-mono text-[11px] tabular-nums text-[var(--text-3)]">
            #{task.seq}
          </span>
        )}
        <span className="min-w-0 flex-1 truncate text-[13px] text-[var(--text-0)]">
          {task.title}
        </span>
        {task.acceptance_criteria.length > 0 && (
          <span className="shrink-0 font-mono text-[11px] tabular-nums text-[var(--text-3)]">
            {done}/{task.acceptance_criteria.length}
          </span>
        )}
      </div>
      <div className="mt-1.5 flex items-center gap-2">
        <select
          value={task.status}
          disabled={!workspaceId}
          onChange={(e) => {
            if (workspaceId) {
              void updateStatus(workspaceId, task.id, e.target.value as TaskStatus)
            }
          }}
          className="rounded border border-[var(--border)] bg-[var(--panel)] px-1.5 py-0.5 text-[11px] text-[var(--text-1)]"
        >
          {/* archived 不在候选里，但历史任务可能已是该状态，补一个选项免得 select 空着 */}
          {(MANUAL_STATUSES.includes(task.status)
            ? MANUAL_STATUSES
            : [...MANUAL_STATUSES, task.status]
          ).map((s) => (
            <option key={s} value={s}>{taskStatusLabel(s)}</option>
          ))}
        </select>
        {task.assignee_name && (
          <span className="min-w-0 truncate text-[11px] text-[var(--text-3)]">
            {task.assignee_name}
          </span>
        )}
        <button
          type="button"
          disabled={!workspaceId}
          onClick={() => { if (workspaceId) void archive(workspaceId, task.id) }}
          className="ml-auto flex h-6 w-6 shrink-0 items-center justify-center rounded text-[var(--text-3)] hover:bg-[var(--hover)] hover:text-[var(--text-1)]"
          title="归档"
        >
          <Archive size={13} />
        </button>
      </div>
      {task.blocker_reason && (
        <div className="mt-1.5 text-[11.5px] leading-[1.5] text-[var(--warning)]">
          {task.blocker_reason}
        </div>
      )}
    </div>
  )
}
