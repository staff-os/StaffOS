// 任务状态的统一呈现：对话内联卡片与右侧任务面板共用，避免两处各画一套图标。
import { CircleCheck, CircleDashed, CircleDot, CircleSlash, CircleX } from 'lucide-react'
import type { TaskStatus } from '@/lib/agent-events'
import { cn } from '@/lib/utils'

const STATUS_LABEL: Record<TaskStatus, string> = {
  pending: '待处理',
  in_progress: '进行中',
  done: '已完成',
  blocked: '受阻',
  failed: '失败',
  archived: '已归档',
}

export function taskStatusLabel(status: TaskStatus): string {
  return STATUS_LABEL[status] ?? status
}

export function TaskStatusIcon({ status, size = 16 }: { status: TaskStatus; size?: number }) {
  switch (status) {
    case 'done':
      return <CircleCheck size={size} className="text-[var(--success)]" />
    case 'in_progress':
      return <CircleDot size={size} className="animate-pulse text-[var(--accent)]" />
    case 'failed':
      return <CircleX size={size} className="text-[var(--danger)]" />
    case 'blocked':
      return <CircleSlash size={size} className="text-[var(--warning)]" />
    case 'archived':
      return <CircleCheck size={size} className="text-[var(--text-3)]" />
    default:
      return <CircleDashed size={size} className="text-[var(--text-3)]" />
  }
}

/** 状态徽章。截图里的 `pending` / `in_progress` 小标签。 */
export function TaskStatusBadge({ status }: { status: TaskStatus }) {
  return (
    <span
      className={cn(
        'shrink-0 rounded px-1.5 py-0.5 font-mono text-[10px] leading-none',
        'bg-[var(--panel-2)]',
        status === 'in_progress' && 'bg-[var(--accent-soft)] text-[var(--accent-strong)]',
        status === 'done' && 'text-[var(--success)]',
        status === 'failed' && 'text-[var(--danger)]',
        status === 'blocked' && 'text-[var(--warning)]',
        (status === 'pending' || status === 'archived') && 'text-[var(--text-3)]',
      )}
    >
      {status}
    </span>
  )
}
