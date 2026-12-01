// 让任务面板跟上工作区的真实状态。
//
// 只靠对话事件流是不够的：任务也会被定时任务、别的 agent、或人工在黑板页改动，
// 这些都不属于任何一轮 run。所以切会话时拉一次全量打底，然后订阅工作区 SSE 增量。
import { useEffect } from 'react'
import { useWorkbenchStore } from '@/store/workbench'
import { useTasksStore, type TaskDetail } from '@/store/tasks'
import { subscribeWorkspaceEvents } from '@/agentos/groupChat/workspaceEvents'

export function useSessionTasks(): void {
  const workspaceId = useWorkbenchStore((s) => s.workspaceId)
  const sessionId = useWorkbenchStore((s) => s.currentSessionId)

  useEffect(() => {
    const { fetchForSession, reset } = useTasksStore.getState()
    if (!workspaceId || !sessionId) {
      reset()
      return
    }
    // 先清空：切会话时旧会话的任务必须立刻消失，不能等拉取回来才换掉。
    reset()
    void fetchForSession(workspaceId, sessionId)

    const ac = new AbortController()
    void subscribeWorkspaceEvents(workspaceId, (name, data) => {
      if (name !== 'task:created' && name !== 'task:updated') return
      const task = data as unknown as TaskDetail
      if (!task?.id) return
      // 工作区 SSE 是全工作区广播，面板只认当前会话的任务。
      if (task.session_id !== sessionId) return
      useTasksStore.getState().upsert(task)
    }, ac.signal)

    return () => ac.abort()
  }, [workspaceId, sessionId])
}
