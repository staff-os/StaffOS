// 工作台任务状态。
//
// 两个来源，职责分开：
//   - agentRun.tasks（run 内快照）：驱动对话里的内联卡片。只认本轮事件流，
//     这样历史轮次的卡片永远停在它当时的样子。
//   - 这里的 byId（工作区最新真相）：驱动右侧任务面板。由会话切换时的一次拉取
//     打底，之后靠 workspace SSE 增量更新——它要反映定时任务、其它 agent、
//     人工在黑板页的改动，而这些都不属于任何一轮对话。
import { create } from 'zustand'
import { api } from '@/lib/api'
import type { TaskStatus } from '@/lib/agent-events'

export interface AcceptanceItem {
  text: string
  done: boolean
  /** 谁判的。后端目前只写 'grader'；人工改判会清空。 */
  judged_by?: string | null
  /** 判定理由。判为不满足时也有——「还差什么」正是要看的那句。 */
  reason?: string
}

/** 任务全量，对应后端 TaskInfo。 */
export interface TaskDetail {
  id: string
  workspace_id: string
  title: string
  description: string | null
  status: TaskStatus
  priority: string
  assignee_instance_id: string | null
  assignee_name: string | null
  seq: number | null
  session_id: string | null
  run_id: string | null
  acceptance_criteria: AcceptanceItem[]
  origin: string
  blocker_reason: string | null
  started_at: string | null
  completed_at: string | null
  created_at: string
  updated_at: string
}

/** 面板分组顺序：进行中的最需要被看见，已完成的沉底。 */
export const TASK_GROUPS: { status: TaskStatus; label: string }[] = [
  { status: 'in_progress', label: '进行中' },
  { status: 'pending', label: '待处理' },
  { status: 'blocked', label: '受阻' },
  { status: 'failed', label: '失败' },
  { status: 'done', label: '已完成' },
]

interface TasksState {
  byId: Record<string, TaskDetail>
  /** 正在拉取全量的任务 id，避免同一张卡片展开时重复请求。 */
  loading: Set<string>
  listLoaded: boolean

  /** 拉取当前会话的任务，切换会话时调用。 */
  fetchForSession: (workspaceId: string, sessionId: string) => Promise<void>
  /** 按需拉单个任务全量（卡片展开时）。 */
  fetchOne: (workspaceId: string, taskId: string) => Promise<void>
  /** SSE 推来的任务变更。 */
  upsert: (task: TaskDetail) => void
  updateStatus: (
    workspaceId: string, taskId: string, status: TaskStatus,
  ) => Promise<void>
  archive: (workspaceId: string, taskId: string) => Promise<void>
  reset: () => void
}

export const useTasksStore = create<TasksState>((set, get) => ({
  byId: {},
  loading: new Set(),
  listLoaded: false,

  async fetchForSession(workspaceId, sessionId) {
    if (!workspaceId || !sessionId) return
    try {
      const res = await api.get<TaskDetail[]>(
        `/workspaces/${workspaceId}/blackboard/tasks?session_id=${encodeURIComponent(sessionId)}`,
      )
      const byId: Record<string, TaskDetail> = {}
      for (const t of res.data ?? []) byId[t.id] = t
      set({ byId, listLoaded: true })
    } catch {
      // 面板拉取失败不该打断对话；内联卡片仍由事件流驱动。
      set({ listLoaded: true })
    }
  },

  async fetchOne(workspaceId, taskId) {
    if (!workspaceId || get().loading.has(taskId)) return
    set((s) => ({ loading: new Set(s.loading).add(taskId) }))
    try {
      const res = await api.get<TaskDetail>(
        `/workspaces/${workspaceId}/blackboard/tasks/${taskId}`,
      )
      if (res.data) get().upsert(res.data)
    } catch {
      /* 卡片降级为只显示事件里的精简字段 */
    } finally {
      set((s) => {
        const next = new Set(s.loading)
        next.delete(taskId)
        return { loading: next }
      })
    }
  },

  upsert(task) {
    set((s) => {
      const prev = s.byId[task.id]
      // 乱序保护：SSE 与 HTTP 响应会赛跑，旧快照不该盖掉新状态。
      if (prev && prev.updated_at > task.updated_at) return s
      return { byId: { ...s.byId, [task.id]: { ...prev, ...task } } }
    })
  },

  async updateStatus(workspaceId, taskId, status) {
    const res = await api.put<TaskDetail>(
      `/workspaces/${workspaceId}/blackboard/tasks/${taskId}`, { status },
    )
    if (res.data) get().upsert(res.data)
  },

  async archive(workspaceId, taskId) {
    await api.post(`/workspaces/${workspaceId}/blackboard/tasks/${taskId}/archive`)
    set((s) => {
      const next = { ...s.byId }
      delete next[taskId]
      return { byId: next }
    })
  },

  reset() {
    set({ byId: {}, loading: new Set(), listLoaded: false })
  },
}))
