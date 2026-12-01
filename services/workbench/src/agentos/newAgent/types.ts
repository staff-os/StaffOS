// types.ts — 新建智能体向导的共享类型与默认值。
export interface EngineItem {
  runtime_id: string
  display_name: string
  display_description: string
  display_tags: string[]
  display_powered_by: string
  order: number
  available: boolean
  /** 能否挂进共享宿主。不支持的引擎一个容器只跑一个 agent，只能独占。 */
  shareable?: boolean
}

export interface EngineVersionItem {
  id: string
  image_tag: string
  version: string
  is_default: boolean
  release_notes: string | null
}

export interface SpecPreset {
  key: string
  label: string
  desc: string
  cpu: number
  memory: number
  storage: number
  cpu_request: string
  cpu_limit: string
  mem_request: string
  mem_limit: string
  quota_cpu: string
  quota_mem: string
}

export interface ClusterItem {
  id: string
  name: string
  compute_provider: string
  status?: string
}

/** 模板列表项，对应后端 InstanceTemplateInfo（只取向导用得到的字段）。 */
export interface TemplateItem {
  id: string
  name: string
  slug: string
  description?: string | null
  short_description?: string | null
  icon?: string | null
  category?: string | null
  author: string
  tags?: string[]
  use_count?: number
  spec_summary?: {
    runtime?: string | null
    spec_key?: string | null
    skill_count?: number
    required_skill_count?: number
    credential_count?: number
    starters?: string[]
    tags?: string[]
  } | null
}

/** 预检项，对应后端 PrecheckItem。 */
export interface PreflightItem {
  name: string
  status: 'pass' | 'fail' | 'warning'
  message: string
}

export interface WizardData {
  // step 0：模板选择。blank 走原来的空白创建路径。
  mode: 'template' | 'blank'
  templateId: string
  templateSlug: string
  // quick 只留「选模板 → 基础信息」两步，其余取默认值（见 quickDefaults.ts）；
  // 空白创建没有模板可依，只能是 full。
  flow: 'quick' | 'full'
  // step 1
  name: string
  avatarUrl: string
  description: string
  style: string
  // step 2
  runtime: string
  imageVersion: string
  specKey: string
  spec: SpecPreset | null
  storageGi: number
  clusterId: string
  // 独占一个容器，而不是挂进共享宿主。共享是秒级的，独占要拉镜像起容器，分钟级；
  // 独占才有必要选规格 / 镜像版本 / 集群，否则这三项跟随宿主。
  // **null = 用户没表态**，提交时不带这个字段，由后端按 SHARED_HOST_DEFAULT_ATTACH
  // 决定。前端不该把自己以为的默认值硬塞回去 —— 平台把开关关掉时，那个「默认」
  // 就是错的，而且会让运维的全局回退失效。
  dedicated: boolean | null
  // 没有模型这一项：凭据与模型白名单统一由管理端「模型」维护，创建时不带
  // llm_configs，后端按组织级配置补齐。
  // step 3
  skillSlugs: string[]
  // step 4
  kbIds: string[]
}

export const STORAGE_ANCHORS = [20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120, 130, 140, 150, 160, 170, 180, 190, 200]
export const STORAGE_LABELS = [20, 60, 100, 150, 200]

// 与 portal buildDefaultSpecPresets 对齐的回退预设（/spec-presets 不可用时使用）。
export const DEFAULT_SPEC_PRESETS: SpecPreset[] = [
  { key: 'small', label: '轻量', desc: '写周报、查资料、日常问答', cpu: 2, memory: 4, storage: 20, cpu_request: '500m', cpu_limit: '2', mem_request: '1Gi', mem_limit: '4Gi', quota_cpu: '2', quota_mem: '4Gi' },
  { key: 'medium', label: '标准', desc: '代码审查、文档生成、会议纪要', cpu: 4, memory: 8, storage: 40, cpu_request: '1', cpu_limit: '4', mem_request: '2Gi', mem_limit: '8Gi', quota_cpu: '4', quota_mem: '8Gi' },
  { key: 'large', label: '高性能', desc: '浏览器自动化、代码开发、数据分析', cpu: 8, memory: 16, storage: 60, cpu_request: '2', cpu_limit: '8', mem_request: '4Gi', mem_limit: '16Gi', quota_cpu: '8', quota_mem: '16Gi' },
]

export function emptyWizardData(): WizardData {
  return {
    mode: 'blank', templateId: '', templateSlug: '', flow: 'full',
    name: '', avatarUrl: '', description: '', style: '',
    runtime: 'qwenpaw', imageVersion: '', specKey: 'small', spec: null, storageGi: 20, clusterId: '',
    dedicated: null,
    skillSlugs: [],
    kbIds: [],
  }
}

// name → slug：ascii 化 + 随机后缀；中文等无 ascii 残留时退化为 agent-<rand>。slug 仅内部标识。
export function deriveSlug(name: string): string {
  const base = name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 24)
    .replace(/-+$/g, '')
  const rand = Math.random().toString(36).slice(2, 8)
  return base ? `${base}-${rand}` : `agent-${rand}`
}
