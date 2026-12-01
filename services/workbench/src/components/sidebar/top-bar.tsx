import type { FC } from 'react'
import { ListChecks, PackageOpen, PanelLeft, SquarePen } from 'lucide-react'
import { currentInstance, currentSession, useWorkbenchStore } from '@/store/workbench'

// Top bar: sidebar toggle, conversation title, employee identity, new chat.
export const TopBar: FC<{
  onToggleSidebar: () => void
  onNewChat: () => void
  onOpenArtifacts: () => void
  artifactCount: number
  onOpenTasks: () => void
  taskCount: number
}> = ({ onToggleSidebar, onNewChat, onOpenArtifacts, artifactCount, onOpenTasks, taskCount }) => {
  const session = useWorkbenchStore(currentSession)
  const instance = useWorkbenchStore(currentInstance)
  const title = session?.title || instance?.display_name || instance?.name || '智能工作台'

  return (
    <header className="flex h-12 shrink-0 items-center gap-2 border-b border-[var(--border)] bg-[var(--panel)] px-3">
      <button
        type="button"
        onClick={onToggleSidebar}
        className="flex h-8 w-8 items-center justify-center rounded-lg text-[var(--text-2)] transition-colors hover:bg-[var(--hover)]"
        title="切换侧栏"
      >
        <PanelLeft size={17} />
      </button>
      <div className="min-w-0 flex-1 truncate text-[14px] font-medium text-[var(--text-0)]">
        {title}
      </div>
      {instance && (
        <div className="flex items-center gap-2 rounded-full border border-[var(--border)] px-2 py-1">
          <span
            className="flex h-5 w-5 items-center justify-center rounded-full text-[11px] font-semibold text-white"
            style={{ background: instance.theme_color || 'var(--accent)' }}
          >
            {(instance.display_name || instance.name || '?').slice(0, 1).toUpperCase()}
          </span>
          <span className="max-w-[140px] truncate text-[12.5px] text-[var(--text-1)]">
            {instance.display_name || instance.name}
          </span>
        </div>
      )}
      {taskCount > 0 && (
        <button
          type="button"
          onClick={onOpenTasks}
          className="flex h-8 items-center gap-1 rounded-lg px-2 text-[var(--text-2)] transition-colors hover:bg-[var(--hover)]"
          title="任务"
        >
          <ListChecks size={17} />
          <span className="text-[12px] tabular-nums">{taskCount}</span>
        </button>
      )}
      {artifactCount > 0 && (
        <button
          type="button"
          onClick={onOpenArtifacts}
          className="flex h-8 items-center gap-1 rounded-lg px-2 text-[var(--text-2)] transition-colors hover:bg-[var(--hover)]"
          title="成果产物"
        >
          <PackageOpen size={17} />
          <span className="text-[12px] tabular-nums">{artifactCount}</span>
        </button>
      )}
      <button
        type="button"
        onClick={onNewChat}
        className="flex h-8 w-8 items-center justify-center rounded-lg text-[var(--text-2)] transition-colors hover:bg-[var(--hover)]"
        title="新对话"
      >
        <SquarePen size={17} />
      </button>
    </header>
  )
}
