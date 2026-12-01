// api.ts — 智能体市场的请求封装（技能检索在 skillSearch.ts）。
import { api } from '@/lib/api'

/** 平台在用的一条 MCP 连接（跨智能体聚合，见后端 GET /workbench/mcp-servers）。 */
export interface McpCatalogItem {
  name: string
  transport: string
  /** stdio 是命令行，http/sse 是 URL。 */
  target: string
  active_count: number
  instances: { id: string; name: string; is_active: boolean }[]
}

export async function listMcpCatalog(): Promise<McpCatalogItem[]> {
  const { data } = await api.get<McpCatalogItem[]>('/workbench/mcp-servers')
  return data || []
}

export interface SopListItem {
  id: string
  name: string
  slug: string
  description: string | null
  status: string
  version: string
  node_count: number
  updated_at: string | null
}

export async function listSops(): Promise<SopListItem[]> {
  const { data } = await api.get<SopListItem[]>('/sops?page=1&page_size=100')
  return data || []
}

/** 预览编译出来的 SKILL.md —— SOP 最终是以技能的形态装到员工身上的。 */
export interface SopPreview {
  skill_md: string
  short_description: string
}

export async function previewSop(sopId: string): Promise<SopPreview> {
  const { data } = await api.get<SopPreview>(`/sops/${sopId}/preview`)
  return data || { skill_md: '', short_description: '' }
}

/** 把技能装到某位员工名下（技能是按实例安装的，市场页没有「当前员工」上下文）。 */
export async function installSkill(agentId: string, slug: string): Promise<void> {
  await api.post(`/instances/${agentId}/skills/install`, { skill_slug: slug })
}
