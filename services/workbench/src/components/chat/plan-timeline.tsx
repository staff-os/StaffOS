import { CircleCheck, CircleDashed, CircleDot, CircleX, MinusCircle } from 'lucide-react'
import { useWorkbenchStore } from '@/store/workbench'
import { useAgentRunStore } from '@/store/agentRun'
import type { StepStatus } from '@/lib/agent-events'
import { cn } from '@/lib/utils'

// Task Progress visualization. assistant-ui has no native plan concept, so this
// is a custom panel bound to the active run's plan steps in our store.
// Re-renders as plan.*/step.* events mutate run.plan.
function StepIcon({ status }: { status: StepStatus }) {
  switch (status) {
    case 'done':
      return <CircleCheck size={16} className="text-[var(--success)]" />
    case 'running':
      return <CircleDot size={16} className="animate-pulse text-[var(--accent)]" />
    case 'failed':
      return <CircleX size={16} className="text-[var(--danger)]" />
    case 'skipped':
      return <MinusCircle size={16} className="text-[var(--text-3)]" />
    default:
      return <CircleDashed size={16} className="text-[var(--text-3)]" />
  }
}

export function PlanTimeline() {
  const currentRunId = useWorkbenchStore((s) => s.currentRunId)
  const plan = useAgentRunStore((s) => (currentRunId ? s.runs[currentRunId]?.plan : undefined))

  if (!plan || plan.length === 0) return null
  const completed = plan.filter((s) => s.status === 'done' || s.status === 'skipped').length

  return (
    <div className="mb-4 w-full rounded-xl border border-[var(--border)] bg-[var(--panel)] px-4 py-3">
      <div className="mb-2 flex items-center gap-2 text-[10px] uppercase tracking-wider text-[var(--text-3)]">
        <CircleDashed size={12} />
        <span>Plan</span>
        <span className="ml-auto font-mono text-[var(--text-2)]">
          {completed}/{plan.length}
        </span>
      </div>
      <div className="space-y-1">
        {plan.map((step, i) => (
          <div
            key={step.id}
            className={cn(
              'flex items-center gap-2.5 rounded-md px-2 py-1.5 transition-colors',
              step.status === 'running'
                ? 'bg-[var(--accent-soft)] ring-1 ring-inset ring-[#dee8ff]'
                : 'hover:bg-[var(--hover)]',
            )}
          >
            <span className="flex h-5 w-5 shrink-0 items-center justify-center">
              <StepIcon status={step.status} />
            </span>
            <span className="w-4 shrink-0 font-mono text-[10px] tabular-nums text-[var(--text-3)]">
              {i + 1}
            </span>
            <span
              className={cn(
                'flex-1 text-[13px]',
                step.status === 'running'
                  ? 'font-medium text-[var(--text-0)]'
                  : step.status === 'pending'
                    ? 'text-[var(--text-2)]'
                    : 'text-[var(--text-1)]',
              )}
            >
              {step.title}
            </span>
            {step.summary && (
              <span className="max-w-[40%] truncate text-[11px] text-[var(--text-3)]">
                {step.summary}
              </span>
            )}
          </div>
        ))}
      </div>
    </div>
  )
}
