// projectApi.ts — 项目（工作空间）API 封装，工作台切换器与管理端项目页共用。
// 列表接口后端返回 PaginatedResponse，经 lib/api 信封后 res.data 即数组，不要二次取 .data。
import { api } from '@/lib/api'

export type ProjectStatus = 'active' | 'completed' | 'archived'
export type ProjectRole = 'owner' | 'admin' | 'member' | 'viewer' | 'org_admin'

export interface Project {
  id: string
  title: string
  description: string
  objective: string
  status: ProjectStatus
  /** 组织默认项目：全组织成员自动可见，不可删除。 */
  is_default: boolean
  created_by: string
  owner_id: string | null
  workspace_id: string | null
  created_at: string
  updated_at: string
  instance_count: number
  kb_count: number
  session_count: number
  case_count: number
  member_count: number
  decision_count: number
  deliverable_count: number
  my_role?: ProjectRole | null
}

export interface ProjectDecision {
  id: string
  project_id: string
  content: string
  decided_by: string
  decided_by_type: string
  source_session_id?: string | null
  source_message_id?: string | null
  created_at: string
}

export interface ProjectDeliverable {
  id: string
  project_id: string
  name: string
  kind: 'file' | 'note' | 'link'
  storage_key?: string | null
  content?: string | null
  url?: string | null
  source_session_id?: string | null
  created_at: string
}

export interface ProjectMember {
  id: string
  project_id: string
  user_id: string
  user_name?: string | null
  user_email?: string | null
  role: string
  created_at: string
}

/** 项目只读概览：基础信息 + 名下资源清单。 */
export interface ProjectOverview extends Project {
  instances: { id: string; name: string }[]
  knowledge_bases: { id: string; name: string; visibility: string }[]
}

function qs(params?: Record<string, unknown>): string {
  if (!params) return ''
  const entries = Object.entries(params).filter(
    ([, v]) => v !== undefined && v !== null && v !== '',
  )
  if (!entries.length) return ''
  return '?' + entries.map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`).join('&')
}

export const projectApi = {
  list: (params?: { status?: ProjectStatus; keyword?: string; page?: number; page_size?: number }) =>
    api.get<Project[]>(`/projects${qs(params)}`),
  get: (id: string) => api.get<Project>(`/projects/${id}`),
  overview: (id: string) => api.get<ProjectOverview>(`/projects/${id}/overview`),
  create: (body: {
    title: string
    description?: string
    objective?: string
    workspace_id?: string | null
    owner_id?: string | null
  }) => api.post<Project>('/projects', body),
  update: (id: string, body: Partial<Pick<Project, 'title' | 'description' | 'objective' | 'status'>>) =>
    api.patch<Project>(`/projects/${id}`, body),
  remove: (id: string) => api.delete(`/projects/${id}`),

  decisions: {
    list: (projectId: string) => api.get<ProjectDecision[]>(`/projects/${projectId}/decisions`),
    add: (projectId: string, body: { content: string; decided_by: string; decided_by_type?: string }) =>
      api.post<ProjectDecision>(`/projects/${projectId}/decisions`, body),
    remove: (projectId: string, decisionId: string) =>
      api.delete(`/projects/${projectId}/decisions/${decisionId}`),
  },
  deliverables: {
    list: (projectId: string) => api.get<ProjectDeliverable[]>(`/projects/${projectId}/deliverables`),
    add: (projectId: string, body: { name: string; kind: 'note' | 'link'; content?: string; url?: string }) =>
      api.post<ProjectDeliverable>(`/projects/${projectId}/deliverables`, body),
    remove: (projectId: string, deliverableId: string) =>
      api.delete(`/projects/${projectId}/deliverables/${deliverableId}`),
  },
  members: {
    list: (projectId: string) => api.get<ProjectMember[]>(`/projects/${projectId}/members`),
    add: (projectId: string, body: { user_id: string; role?: string }) =>
      api.post<ProjectMember>(`/projects/${projectId}/members`, body),
    updateRole: (projectId: string, userId: string, role: string) =>
      api.patch<ProjectMember>(`/projects/${projectId}/members/${userId}`, { role }),
    remove: (projectId: string, userId: string) =>
      api.delete(`/projects/${projectId}/members/${userId}`),
  },
}

export const PROJECT_STATUS_LABEL: Record<ProjectStatus, string> = {
  active: '进行中',
  completed: '已完成',
  archived: '已归档',
}
