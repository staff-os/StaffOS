// teamsStore.ts — 工作区（团队）数据。对接 /api/v1/workspaces。
// 单独的小 store，避免改动 portal 同源的 workbench store。
import { create } from 'zustand'
import { api } from '@/lib/api'

/** 后端 AgentBrief（schemas/workspace.py）。 */
export interface WsAgentBrief {
  instance_id: string
  name: string
  display_name?: string | null
  label?: string | null
  slug?: string | null
  status: string
  theme_color?: string | null
}

/** 后端 WorkspaceListItem（schemas/workspace.py）。 */
export interface WorkspaceListItem {
  id: string
  name: string
  description: string
  color: string
  icon: string
  cluster_id?: string | null
  project_id?: string | null
  coordinator_instance_id?: string | null
  agent_count: number
  agents: WsAgentBrief[]
  created_at: string
  last_message_at?: string | null
}

interface ClusterInfo {
  id: string
  name?: string
}

interface TeamsState {
  teams: WorkspaceListItem[]
  loaded: boolean
  fetchTeams: () => Promise<void>
  /** 创建工作区并加入成员，返回新工作区 ID（失败抛错）。 */
  createTeam: (name: string, memberIds: string[]) => Promise<string>
}

export const useTeamsStore = create<TeamsState>((set, get) => ({
  teams: [],
  loaded: false,
  async fetchTeams() {
    try {
      const res = await api.get<WorkspaceListItem[]>('/workspaces')
      set({ teams: res.data ?? [], loaded: true })
    } catch (e) {
      console.error('Failed to fetch workspaces', e)
      set({ loaded: true })
    }
  },
  async createTeam(name, memberIds) {
    // 创建办公室需要 cluster_id：优先沿用已有办公室的集群，否则取集群列表首个。
    let clusterId: string | undefined = get().teams.find((t) => t.cluster_id)?.cluster_id ?? undefined
    if (!clusterId) {
      const cl = await api.get<ClusterInfo[]>('/clusters')
      clusterId = cl.data?.[0]?.id
    }
    if (!clusterId) throw new Error('没有可用集群，无法创建办公室')
    const ws = await api.post<{ id: string }>('/workspaces', { name, cluster_id: clusterId })
    const id = ws.data.id
    for (const instanceId of memberIds) {
      try {
        await api.post(`/workspaces/${id}/agents`, { instance_id: instanceId })
      } catch (e) {
        console.error('Failed to add workspace agent', instanceId, e)
      }
    }
    await get().fetchTeams()
    return id
  },
}))
