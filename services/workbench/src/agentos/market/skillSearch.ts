// skillSearch.ts — 技能检索的共用部分：分类表 + 市场条目类型 + 检索请求。
//
// 市场页和「为某位员工添加技能」弹窗都要检索 /skills，分类表原来只在弹窗里躺着。
// 两处各留一份的话，加一个分类只改了一边，用户就会发现同一个技能在两处归类不同。
import { api } from '@/lib/api'

export interface MarketSkill {
  id: string
  slug: string
  name: string
  description?: string
  short_description?: string
  category?: string
  version?: string
  install_count?: number
  avg_rating?: number
  source_registry?: string
  source_registry_name?: string
}

/** 固定中文分类 → 后端 category slug 集合（best-effort）。「全部」不过滤。 */
export const CATEGORIES: { label: string; cats?: string[] }[] = [
  { label: '全部' },
  { label: 'AI 智能', cats: ['meta', 'evolution', 'ai', 'agent'] },
  { label: '开发工具', cats: ['tools', 'code', 'development'] },
  { label: '效率提升', cats: ['workflow', 'productivity', 'opt', 'optimize'] },
  { label: '数据分析', cats: ['data-analysis', 'search', 'analytics', 'data'] },
  { label: '内容创作', cats: ['content', 'writing', 'document-generation', 'document-processing'] },
  { label: '安全合规', cats: ['security', 'compliance', 'audit'] },
  { label: '通讯协作', cats: ['communication', 'collaboration', 'tencent', 'channel'] },
]

/** 按分类标签过滤（分类在客户端做：后端 category 是自由文本，一个中文分类对多个 slug）。 */
export function filterByCategory(list: MarketSkill[], label: string): MarketSkill[] {
  const cats = CATEGORIES.find((c) => c.label === label)?.cats
  if (!cats) return list
  return list.filter((s) => (s.category ? cats.includes(s.category) : false))
}

/** 检索技能。
 *
 *  后端 /skills 走 RegistryAggregator：SKILL_REGISTRIES 配了外部 registry 就把它们和
 *  本地库一起聚合，没配就只剩本地库。前端不需要判断有没有 registry。 */
export async function fetchMarketSkills(
  keyword: string,
  page: number,
  pageSize: number,
): Promise<MarketSkill[]> {
  const kw = keyword.trim()
  const q = kw ? `&keyword=${encodeURIComponent(kw)}` : ''
  const { data } = await api.get<MarketSkill[]>(
    `/skills?page=${page}&page_size=${pageSize}&sort=popularity${q}`,
  )
  return data || []
}
