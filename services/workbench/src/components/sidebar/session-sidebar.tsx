import type { FC } from 'react'
import { CalendarClock, MessageSquarePlus, Trash2, Users } from 'lucide-react'
import { useWorkbenchStore } from '@/store/workbench'
import { cn } from '@/lib/utils'

// Conversation list + new-chat entry. Mirrors the portal's WorkbenchSidebar.
export const SessionSidebar: FC<{
  onNewChat: () => void
  onOpenAgents: () => void
  onOpenSchedules: () => void
}> = ({
  onNewChat,
  onOpenAgents,
  onOpenSchedules,
}) => {
  const sessions = useWorkbenchStore((s) => s.sessions)
  const currentSessionId = useWorkbenchStore((s) => s.currentSessionId)
  const switchSession = useWorkbenchStore((s) => s.switchSession)
  const deleteSession = useWorkbenchStore((s) => s.deleteSession)

  return (
    <aside className="flex h-full w-60 shrink-0 flex-col border-r border-[var(--border)] bg-[var(--panel-2)]">
      <div className="flex items-center justify-between px-3 py-3">
        <span className="text-[15px] font-semibold text-[var(--text-0)]">智能工作台</span>
        <div className="flex items-center">
          <button
            type="button"
            onClick={onOpenSchedules}
            className="flex h-8 w-8 items-center justify-center rounded-lg text-[var(--text-2)] transition-colors hover:bg-[var(--hover)]"
            title="定时任务"
          >
            <CalendarClock size={17} />
          </button>
          <button
            type="button"
            onClick={onOpenAgents}
            className="flex h-8 w-8 items-center justify-center rounded-lg text-[var(--text-2)] transition-colors hover:bg-[var(--hover)]"
            title="选择 AI 员工"
          >
            <Users size={17} />
          </button>
        </div>
      </div>
      <div className="px-2">
        <button
          type="button"
          onClick={onNewChat}
          className="flex w-full items-center gap-2 rounded-lg border border-[var(--border)] bg-[var(--panel)] px-3 py-2 text-[13px] font-medium text-[var(--text-1)] transition-colors hover:bg-[var(--hover)]"
        >
          <MessageSquarePlus size={16} className="text-[var(--accent)]" />
          新对话
        </button>
      </div>
      <nav className="mt-2 flex-1 overflow-y-auto px-2 pb-3">
        {sessions.length === 0 && (
          <div className="px-3 py-6 text-center text-[12.5px] text-[var(--text-3)]">暂无会话</div>
        )}
        {sessions.map((s) => (
          <div
            key={s.id}
            className={cn(
              'group mb-0.5 flex cursor-pointer items-center gap-2 rounded-lg px-3 py-2 transition-colors',
              s.id === currentSessionId ? 'bg-[var(--selected,#eef0f4)]' : 'hover:bg-[var(--hover)]',
            )}
            onClick={() => void switchSession(s.id)}
          >
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-1.5">
                <span className="truncate text-[13px] text-[var(--text-0)]">
                  {s.title || '新会话'}
                </span>
              </div>
              {s.last_message_preview && (
                <div className="truncate text-[11.5px] text-[var(--text-3)]">
                  {s.last_message_preview}
                </div>
              )}
            </div>
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation()
                if (window.confirm('确定删除此会话？')) {
                  void deleteSession(s.id).then((ok) => {
                    if (!ok) window.alert('删除失败，请稍后重试。')
                  })
                }
              }}
              className="shrink-0 text-[var(--text-3)] opacity-0 transition-opacity hover:text-[var(--danger)] group-hover:opacity-100"
              title="删除会话"
            >
              <Trash2 size={14} />
            </button>
          </div>
        ))}
      </nav>
    </aside>
  )
}
