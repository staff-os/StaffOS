// api.ts — 管理端 API 调用封装
// 复用 @/lib/api 的 api 对象（基于 fetch 的轻量封装，自动注入 JWT、解包 envelope）。
// 按页面分组导出 API 函数，路径与 Portal Vue 组件中的调用保持一致。

import { api, downloadFile } from '@/lib/api'

/* ── 共享类型 ── */

/** 全站用户，来自 `/auth/users`（超管可见）。项目成员选择器用它当候选池。 */
export interface UserInfo {
  id: string
  name: string
  email: string | null
  username: string | null
  avatar_url: string | null
  role: string
  is_super_admin: boolean
  is_active: boolean
}

export interface ClusterInfo {
  id: string
  name: string
  provider: string
  compute_provider: string
  auth_type: string
  ingress_class: string
  proxy_endpoint: string | null
  api_server_url: string | null
  k8s_version: string | null
  status: string
  health_status: string | null
  token_expires_at: string | null
  last_health_check: string | null
  created_by: string
  created_at: string
  updated_at: string
}

export interface EngineVersion {
  id: string
  runtime: string
  version: string
  image_tag: string
  is_default: boolean
  status: string
  release_notes: string | null
  published_by: string | null
  created_at: string
}

export interface SpecPreset {
  id: string
  name: string
  cpu_request: string
  memory_request: string
  cpu_limit: string
  memory_limit: string
  storage_limit: string
  is_default?: boolean
}

/** 对齐后端 app/schemas/llm.py::OrgModelProviderInfo。 */
export interface ModelProviderConfig {
  id: string
  provider: string
  label: string | null
  api_key_masked: string
  base_url: string | null
  api_type: string | null
  system_token_limit: number | null
  is_active: boolean
  skip_ssl_verify: boolean
  allowed_models: string[] | null
  /** 全站默认模型落在这个供应商上；至多一条为 true。 */
  is_default: boolean
  /** is_default 为 true 时才有意义。 */
  default_model: string | null
  usage_total_tokens: number
  created_by: string
}

export interface AuditLog {
  id: string
  action: string
  actor_id: string
  actor_name: string
  target_type: string
  target_id: string
  details: Record<string, unknown>
  created_at: string
}

export interface LlmReportSummary {
  total_tokens: number
  prompt_tokens: number
  completion_tokens: number
  total_calls: number
  success_calls: number
  error_calls: number
  avg_latency_ms: number
}

export interface LlmReport {
  summary: LlmReportSummary
  timeseries: { date: string; total_tokens: number; calls: number }[]
  by_model: { provider: string; model: string | null; total_tokens: number; calls: number; avg_latency_ms: number }[]
  top_instances: { instance_id: string; instance_name: string | null; total_tokens: number; calls: number }[]
}

/** 运行时平台自省。后端返回的是注册表里写死的声明，不查库。 */
export interface RuntimeAdapterInfo {
  id: string
  description: string
}

export interface RuntimeChannelInfo extends RuntimeAdapterInfo {
  supports_rich_content: boolean
  supports_bidirectional: boolean
}

export interface ComputeProviderInfo {
  compute_id: string
  description: string
  supports_sidecar: boolean
  capabilities: string[]
}

export interface RuntimeInfo {
  runtime_id: string
  description: string
  display_name: string
  display_description: string
  display_tags: string[]
  display_powered_by: string | null
  order: number
  image_registry_key: string | null
  available: boolean
  gateway_port: number
  capabilities: Record<string, boolean>
}

/* ── 用户 ── */

export const userApi = {
  /** 列出全站用户，支持按名称/邮箱/手机号模糊搜索。超管专用。 */
  list: (q?: string) =>
    api.get<UserInfo[]>(`/auth/users${q ? `?q=${encodeURIComponent(q)}` : ''}`),
}

/* ── 机构（组织架构） ── */

/** 对齐后端 app/schemas/organization.py::OrganizationInfo。 */
export interface Organization {
  id: string
  name: string
  alias: string | null
  description: string | null
  code: string | null
  /** 物化路径 `<id>.<id>.`，查子树靠前缀匹配 */
  path: string
  level: number
  job_grade: string | null
  parent_id: string | null
  /** local = 本地维护；其余为外部权威源（如 ebp）同步而来，受托管字段不可改 */
  source: string
  external_id: string | null
  last_synced_at: string | null
  created_at: string | null
  member_count: number
}

export interface OrganizationNode extends Organization {
  children: OrganizationNode[]
}

export interface OrganizationPayload {
  name?: string
  parent_id?: string | null
  alias?: string | null
  description?: string | null
  code?: string | null
  job_grade?: string | null
}

export const organizationApi = {
  getTree: () => api.get<OrganizationNode[]>('/organizations/tree'),
  list: (params: { keyword?: string; parent_id?: string } = {}) => {
    const qs = new URLSearchParams()
    if (params.keyword) qs.set('keyword', params.keyword)
    if (params.parent_id) qs.set('parent_id', params.parent_id)
    const query = qs.toString() ? `?${qs.toString()}` : ''
    return api.get<Organization[]>(`/organizations${query}`)
  },
  get: (id: string) => api.get<Organization>(`/organizations/${id}`),
  create: (payload: OrganizationPayload) =>
    api.post<Organization>('/organizations', payload),
  update: (id: string, payload: OrganizationPayload) =>
    api.patch<Organization>(`/organizations/${id}`, payload),
  remove: (id: string) => api.delete(`/organizations/${id}`),
}

/* ── 用户管理（管理端账号档案） ── */

export interface UserOrgRef {
  id: string
  name: string
  path: string
}

/** 对齐后端 app/schemas/user_admin.py::UserAdminInfo。 */
export interface AdminUser {
  id: string
  name: string
  username: string | null
  email: string | null
  phone: string | null
  avatar_url: string | null
  employee_no: string | null
  job_title: string | null
  role: string
  is_active: boolean
  is_super_admin: boolean
  must_change_password: boolean
  source: string
  external_id: string | null
  last_synced_at: string | null
  last_login_at: string | null
  created_at: string | null
  primary_org: UserOrgRef | null
  organizations: UserOrgRef[]
}

export interface AdminUserListResponse {
  data: AdminUser[]
  pagination: { page: number; page_size: number; total: number }
}

export interface AdminUserCreatePayload {
  name: string
  username: string
  password: string
  email?: string | null
  phone?: string | null
  role?: string
  employee_no?: string | null
  job_title?: string | null
  primary_org_id?: string | null
  organization_ids?: string[]
  must_change_password?: boolean
}

export interface AdminUserUpdatePayload {
  name?: string
  email?: string | null
  phone?: string | null
  employee_no?: string | null
  job_title?: string | null
  role?: string
  is_active?: boolean
}

export const userAdminApi = {
  list: (params: {
    keyword?: string
    org_id?: string
    include_sub_orgs?: boolean
    is_active?: boolean
    role?: string
    page?: number
    page_size?: number
  } = {}) => {
    const qs = new URLSearchParams()
    qs.set('page', String(params.page ?? 1))
    qs.set('page_size', String(params.page_size ?? 20))
    if (params.keyword) qs.set('keyword', params.keyword)
    if (params.org_id) qs.set('org_id', params.org_id)
    if (params.include_sub_orgs !== undefined) {
      qs.set('include_sub_orgs', String(params.include_sub_orgs))
    }
    if (params.is_active !== undefined) qs.set('is_active', String(params.is_active))
    if (params.role) qs.set('role', params.role)
    return api.get<AdminUser[]>(`/users?${qs.toString()}`) as Promise<AdminUserListResponse>
  },
  create: (payload: AdminUserCreatePayload) => api.post<AdminUser>('/users', payload),
  update: (id: string, payload: AdminUserUpdatePayload) =>
    api.patch<AdminUser>(`/users/${id}`, payload),
  assignOrganizations: (
    id: string, payload: { primary_org_id: string | null; organization_ids: string[] },
  ) => api.put<AdminUser>(`/users/${id}/organizations`, payload),
  resetPassword: (id: string, newPassword?: string) =>
    api.post<{ password: string }>(`/users/${id}/reset-password`, {
      new_password: newPassword ?? null,
    }),
  setSuperAdmin: (id: string, isSuperAdmin: boolean) =>
    api.put<AdminUser>(`/users/${id}/super-admin`, { is_super_admin: isSuperAdmin }),
  remove: (id: string) => api.delete(`/users/${id}`),
}

/* ── 集群管理 ── */

export const clusterApi = {
  list: () => api.get<ClusterInfo[]>('/clusters'),
  get: (id: string) => api.get<ClusterInfo>(`/clusters/${id}`),
  create: (payload: { name: string; compute_provider?: string; kubeconfig?: string; provider?: string }) =>
    api.post<ClusterInfo>('/clusters', payload),
  update: (id: string, payload: { name?: string; provider?: string; ingress_class?: string }) =>
    api.put<ClusterInfo>(`/clusters/${id}`, payload),
  delete: (id: string) => api.delete(`/clusters/${id}`),
  testConnection: (id: string) =>
    api.post<{ ok: boolean; version: string | null; nodes: number | null; message: string | null }>(
      `/clusters/${id}/test`,
    ),
  updateKubeconfig: (id: string, kubeconfig: string) =>
    api.post<ClusterInfo>(`/clusters/${id}/kubeconfig`, { kubeconfig }),
  getOverview: (id: string) => api.get(`/clusters/${id}/overview`),
}

/* ── 镜像仓库 ── */

export const registryApi = {
  getSettings: () => api.get<Record<string, string | null>>('/settings'),
  updateSetting: (key: string, value: string | null) =>
    api.put(`/settings/${key}`, { value }),
  getTags: (params: { registry_url?: string; runtime?: string }) => {
    const qs = new URLSearchParams()
    if (params.registry_url) qs.set('registry_url', params.registry_url)
    if (params.runtime) qs.set('runtime', params.runtime)
    return api.get<{ tags: string[] }>(`/registry/tags?${qs.toString()}`)
  },
}

/* ── 引擎版本 ── */

export const engineVersionApi = {
  list: (runtime?: string) => {
    const qs = runtime ? `?runtime=${encodeURIComponent(runtime)}` : ''
    return api.get<EngineVersion[]>(`/engine-versions${qs}`)
  },
  create: (payload: { runtime: string; version: string; image_tag: string; release_notes?: string | null }) =>
    api.post<EngineVersion>('/engine-versions', payload),
  setDefault: (id: string) => api.patch<EngineVersion>(`/engine-versions/${id}`, { is_default: true }),
  deprecate: (id: string) => api.patch<EngineVersion>(`/engine-versions/${id}`, { status: 'deprecated' }),
  delete: (id: string) => api.delete(`/engine-versions/${id}`),
}

/* ── 规格预设 ── */

export const specPresetApi = {
  list: () => api.get<SpecPreset[]>('/spec-presets'),
  create: (payload: Omit<SpecPreset, 'id'>) => api.post<SpecPreset>('/spec-presets', payload),
  update: (id: string, payload: Partial<SpecPreset>) =>
    api.put<SpecPreset>(`/spec-presets/${id}`, payload),
  delete: (id: string) => api.delete(`/spec-presets/${id}`),
}

/* ── 模型 ── */

/** 对齐后端 OrgModelProviderCreate / OrgModelProviderUpdate 的可写字段。 */
export interface ModelProviderPayload {
  provider?: string
  label?: string | null
  api_key?: string
  base_url?: string | null
  api_type?: string | null
  is_active?: boolean
  allowed_models?: string[] | null
  skip_ssl_verify?: boolean
  system_token_limit?: number | null
}

export const llmKeyApi = {
  list: () => api.get<ModelProviderConfig[]>('/model-providers'),
  create: (payload: ModelProviderPayload) =>
    api.post<ModelProviderConfig>('/model-providers', payload),
  update: (id: string, payload: ModelProviderPayload) =>
    api.patch<ModelProviderConfig>(`/model-providers/${id}`, payload),
  delete: (id: string) => api.delete(`/model-providers/${id}`),
  getAvailable: () => api.get<ModelProviderConfig[]>('/model-providers/available'),
  /** 设置系统默认模型，成员新建智能体 / 工作台下拉都以它为准。 */
  setDefaultModel: (payload: { provider: string; model: string }) =>
    api.put<ModelProviderConfig>('/default-model', payload),
  clearDefaultModel: () => api.delete('/default-model'),
}

/* ── Embedding 模型 ── */

/**
 * 内置模型名的保留前缀，与后端 `llm_keys._BUILTIN_NAME_PREFIX` 同值。
 *
 * 平台自带的内置模型名都以此开头。用前缀而不是逐个列名字：内置实现分几档、当前用
 * 的是哪一档，都是后端的部署状态，前端只显示「系统自带」一条，不该跟着变。
 */
export const BUILTIN_MODEL_PREFIX = 'builtin-'

export interface EmbeddingModelConfig {
  id: string
  name: string
  model: string
  base_url?: string | null
  api_key_masked: string
  dimension?: number | null
  is_active: boolean
  skip_ssl_verify: boolean
  created_by: string
}

export interface EmbeddingModelPayload {
  name?: string
  model?: string
  api_key?: string
  base_url?: string | null
  dimension?: number | null
  is_active?: boolean
  skip_ssl_verify?: boolean
}

export interface EmbeddingTestResult {
  ok: boolean
  message: string
  dimension?: number | null
}

/**
 * Rerank 模型。字段与 embedding 几乎一致，少一个 dimension —— rerank 输出的是打分
 * 不是向量，没有维度可言。两者共用 `ModelTableSection` 渲染。
 */
export interface RerankModelConfig {
  id: string
  name: string
  model: string
  base_url?: string | null
  api_key_masked: string
  is_active: boolean
  skip_ssl_verify: boolean
  created_by: string
}

export const rerankModelApi = {
  list: () => api.get<RerankModelConfig[]>('/rerank-models'),
  create: (payload: EmbeddingModelPayload) =>
    api.post<RerankModelConfig>('/rerank-models', payload),
  update: (id: string, payload: EmbeddingModelPayload) =>
    api.patch<RerankModelConfig>(`/rerank-models/${id}`, payload),
  delete: (id: string) => api.delete(`/rerank-models/${id}`),
  test: (payload: {
    model: string
    base_url?: string | null
    api_key?: string
    model_id?: string
    skip_ssl_verify?: boolean
  }) => api.post<EmbeddingTestResult>('/rerank-models/test', payload),
}

export const embeddingModelApi = {
  list: () => api.get<EmbeddingModelConfig[]>('/embedding-models'),
  create: (payload: EmbeddingModelPayload) =>
    api.post<EmbeddingModelConfig>('/embedding-models', payload),
  update: (id: string, payload: EmbeddingModelPayload) =>
    api.patch<EmbeddingModelConfig>(`/embedding-models/${id}`, payload),
  delete: (id: string) => api.delete(`/embedding-models/${id}`),
  /** 编辑已有配置时 api_key 可留空，配合 model_id 用已存的密钥。 */
  test: (payload: {
    model: string
    base_url?: string | null
    api_key?: string
    model_id?: string
    skip_ssl_verify?: boolean
  }) => api.post<EmbeddingTestResult>('/embedding-models/test', payload),
}

/* ── LLM 用量 ── */

export const llmUsageApi = {
  getReport: (params?: { from_time?: string; to_time?: string }) => {
    const qs = new URLSearchParams()
    if (params?.from_time) qs.set('from_time', params.from_time)
    if (params?.to_time) qs.set('to_time', params.to_time)
    const query = qs.toString() ? `?${qs.toString()}` : ''
    return api.get(`/llm-usage-report${query}`)
  },
}

/* ── 运维概览 ── */

export interface PlatformOverview {
  instances: {
    total: number
    running: number
    failed: number
    by_status: Record<string, number>
    by_runtime: Record<string, number>
    tunnel_connected: number
  }
  clusters: {
    total: number
    by_health: Record<string, number>
  }
  resources: {
    cpu_cores: number
    mem_bytes: number
    storage_bytes: number
  }
  collaboration: {
    workspaces: number
    projects: number
    users_total: number
    users_active: number
  }
  llm: {
    window_days: number
    total_tokens: number
    total_calls: number
    success_calls: number
  }
}

export const platformOverviewApi = {
  get: (days?: number) =>
    api.get<PlatformOverview>(`/platform-overview${days ? `?days=${days}` : ''}`),
}

/* ── 邮件配置 (SMTP) ── */

export const smtpApi = {
  getSettings: () => api.get<Record<string, string | null>>('/settings'),
  updateSetting: (key: string, value: string | null) =>
    api.put(`/settings/${key}`, { value }),
  test: (email: string) => api.post('/settings/smtp/test', { recipient_email: email }),
}

/* ── 网络路由 ── */

export const networkApi = {
  getSettings: () => api.get<Record<string, string | null>>('/settings'),
  updateSetting: (key: string, value: string | null) =>
    api.put(`/settings/${key}`, { value }),
}

/* ── 审计日志 ── */

/** Backend returns PaginatedResponse { code, message, data: AuditLog[], pagination: {...} }
 *  which has `data` and `pagination` at the same level (not nested in Envelope). */
export interface AuditListResponse {
  data: AuditLog[]
  pagination: { page: number; page_size: number; total: number }
}

export const auditApi = {
  list: (params: {
    page?: number
    page_size?: number
    action?: string
    target_type?: string
    actor_id?: string
    from_time?: string
    to_time?: string
  } = {}) => {
    const qs = new URLSearchParams()
    qs.set('page', String(params.page ?? 1))
    qs.set('page_size', String(params.page_size ?? 20))
    if (params.action) qs.set('action', params.action)
    if (params.target_type) qs.set('target_type', params.target_type)
    if (params.actor_id) qs.set('actor_id', params.actor_id)
    if (params.from_time) qs.set('from_time', params.from_time)
    if (params.to_time) qs.set('to_time', params.to_time)
    return api.get<AuditLog[]>(
      `/audit/audit-logs?${qs.toString()}`,
    ) as Promise<AuditListResponse>
  },
  export: (params: {
    action?: string
    target_type?: string
    actor_id?: string
    from_time?: string
    to_time?: string
  } = {}) => {
    const qs = new URLSearchParams()
    if (params.action) qs.set('action', params.action)
    if (params.target_type) qs.set('target_type', params.target_type)
    if (params.actor_id) qs.set('actor_id', params.actor_id)
    if (params.from_time) qs.set('from_time', params.from_time)
    if (params.to_time) qs.set('to_time', params.to_time)
    return downloadFile(`/audit/audit-logs/export?${qs.toString()}`)
  },
}

/* ── SOP（标准操作流程） ── */

export interface SopNodeData {
  node_id: string
  type: string
  name: string
  instruction: string | null
  optional: boolean
  condition: string | null
  expected_user_info: string[]
  allowed_actions: string[]
  knowledge_scope: Record<string, unknown>
  retry_policy: Record<string, unknown>
  extra_metadata: Record<string, unknown>
}

export interface SopEdgeData {
  source_node_id: string
  next_node_id: string
  condition: string | null
  priority: number
  label: string | null
}

export interface SopListItem {
  id: string
  name: string
  slug: string
  description: string | null
  status: string
  version: string
  compiled_skill_id: string | null
  node_count: number
  created_at: string | null
  updated_at: string | null
}

export interface SopInfo {
  id: string
  name: string
  slug: string
  description: string | null
  org_id: string | null
  status: string
  version: string
  created_by: string | null
  compiled_skill_id: string | null
  trigger_intents: string[]
  goal: string[]
  required_info: string[]
  start_node_id: string | null
  terminal_node_ids: string[]
  nodes: (SopNodeData & { id: string; sop_id: string; sort_order: number })[]
  edges: (SopEdgeData & { id: string; sop_id: string })[]
  created_at: string | null
  updated_at: string | null
}

export interface SopCreatePayload {
  name: string
  slug: string
  description?: string | null
  trigger_intents?: string[]
  goal?: string[]
  required_info?: string[]
  nodes?: SopNodeData[]
  edges?: SopEdgeData[]
  start_node_id?: string | null
  terminal_node_ids?: string[]
}

export interface SopUpdatePayload {
  name?: string
  description?: string | null
  trigger_intents?: string[]
  goal?: string[]
  required_info?: string[]
  nodes?: SopNodeData[]
  edges?: SopEdgeData[]
  start_node_id?: string | null
  terminal_node_ids?: string[]
}

export interface SopPreview {
  skill_md: string
  short_description: string
}

/** 实例已安装的 SOP 项，来自 GET /instances/{id}/sops */
export interface InstanceSopItem {
  instance_skill_id: string
  skill_id: string
  sop_id: string | null
  sop_name: string
  sop_slug: string
  sop_description: string | null
  version: string
  status: string
  installed_at: string | null
}

export const sopApi = {
  list: (params: { page?: number; page_size?: number; status?: string } = {}) => {
    const qs = new URLSearchParams()
    qs.set('page', String(params.page ?? 1))
    qs.set('page_size', String(params.page_size ?? 20))
    if (params.status) qs.set('status', params.status)
    return api.get<SopListItem[]>(`/sops?${qs.toString()}`) as Promise<{
      data: SopListItem[]
      pagination: { page: number; page_size: number; total: number }
    }>
  },
  get: (id: string) => api.get<SopInfo>(`/sops/${id}`),
  create: (payload: SopCreatePayload) => api.post<SopInfo>('/sops', payload),
  update: (id: string, payload: SopUpdatePayload) => api.put<SopInfo>(`/sops/${id}`, payload),
  delete: (id: string) => api.delete(`/sops/${id}`),
  publish: (id: string) => api.post<SopInfo>(`/sops/${id}/publish`),
  preview: (id: string) => api.get<SopPreview>(`/sops/${id}/preview`),
  install: (id: string, instanceId: string) =>
    api.post<{ sop_id: string; instance_id: string; skill_slug: string; installed: boolean }>(
      `/sops/${id}/install`,
      { instance_id: instanceId },
    ),
  listInstanceSops: (instanceId: string) =>
    api.get<InstanceSopItem[]>(`/instances/${instanceId}/sops`),
}

/* ── 通用 Settings 读写（供 SMTP / 网络路由 / 镜像仓库 共用） ── */

export const settingsApi = {
  getAll: () => api.get<Record<string, string | null>>('/settings'),
  set: (key: string, value: string | null) => api.put(`/settings/${key}`, { value }),
  setMany: async (entries: Record<string, string | null>) => {
    await Promise.all(
      Object.entries(entries).map(([key, value]) =>
        api.put(`/settings/${key}`, { value }),
      ),
    )
  },
}

/* ── LLM 用量报表（Admin API） ── */

export const llmAnalyticsApi = {
  getReport: (params?: { from_time?: string; to_time?: string }) => {
    const qs = new URLSearchParams()
    if (params?.from_time) qs.set('from_time', params.from_time)
    if (params?.to_time) qs.set('to_time', params.to_time)
    const query = qs.toString() ? `?${qs.toString()}` : ''
    return api.get<LlmReport>(`/admin/llm-analytics/report${query}`)
  },
}

/* ── 运行时平台（Admin API） ── */

export const runtimeApi = {
  listRuntimes: () => api.get<RuntimeInfo[]>('/admin/runtime/runtimes'),
  listComputeProviders: () => api.get<ComputeProviderInfo[]>('/admin/runtime/compute-providers'),
  listTransportAdapters: () => api.get<RuntimeAdapterInfo[]>('/admin/runtime/transport-adapters'),
  listContextBridges: () => api.get<RuntimeAdapterInfo[]>('/admin/runtime/context-bridges'),
  listChannels: () => api.get<RuntimeChannelInfo[]>('/admin/runtime/channels'),
  listHooks: () => api.get<{ global_events: string[]; type_events: Record<string, string[]> }>('/admin/runtime/hooks'),
  getPipelineInfo: () => api.get<{ middlewares: string[] }>('/admin/runtime/middleware-pipeline'),
}

/* ── 托管环境（Environment） ── */

/** 这份 networking 声明里，哪几条真的落进了 NetworkPolicy。 */
export interface NetworkingEnforcement {
  mode: 'unrestricted' | 'limited'
  enforced_cidrs: string[]
  unenforced_hosts: string[]
  note: string | null
}

export interface EnvironmentInfo {
  id: string
  name: string
  description: string | null
  config: Record<string, unknown>
  config_hash: string
  status: 'active' | 'archived'
  org_id: string | null
  created_by: string
  created_at: string
  updated_at: string
  archived_at: string | null
  networking_enforcement: NetworkingEnforcement | null
  packages_manifest: { manager: string; packages: string[] }[]
  instance_count: number
}

export interface EnvironmentPayload {
  name: string
  description?: string | null
  config: Record<string, unknown>
}

export const environmentApi = {
  list: (includeArchived = false) =>
    api.get<EnvironmentInfo[]>(`/admin/environments?include_archived=${includeArchived}`),
  get: (id: string) => api.get<EnvironmentInfo>(`/admin/environments/${id}`),
  create: (body: EnvironmentPayload) => api.post<EnvironmentInfo>('/admin/environments', body),
  update: (id: string, body: Partial<EnvironmentPayload>) =>
    api.patch<EnvironmentInfo>(`/admin/environments/${id}`, body),
  archive: (id: string) => api.post<EnvironmentInfo>(`/admin/environments/${id}/archive`, {}),
  remove: (id: string) => api.delete<{ deleted: boolean }>(`/admin/environments/${id}`),
}

/* ── 会话管理（Admin API） ── */

export interface AdminSession {
  id: string
  title: string
  status: string
  kind: string
  user_id: string
  user_name: string | null
  workspace_id: string
  project_id: string | null
  instance_id: string | null
  instance_display_name: string | null
  message_count: number
  last_message_at: string | null
  last_message_preview: string | null
  created_at: string
}

export interface AdminSessionListResponse {
  sessions: AdminSession[]
  total: number
  page: number
  page_size: number
}

export interface SessionStats {
  total: number
  active: number
  today_new: number
  by_kind: Record<string, number>
}

export interface SessionMessage {
  id: string
  sender_type: string
  sender_name: string
  content: string
  created_at: string
  attachments: Record<string, unknown>[] | null
  run_id: string | null
}

export interface SessionMessagesResponse {
  messages: SessionMessage[]
  runs: Record<string, { events: Record<string, unknown>[] }>
  total: number
  page: number
  page_size: number
}

export const sessionAdminApi = {
  list: (params: {
    page?: number
    page_size?: number
    kind?: string
    status?: string
    user_id?: string
    from_time?: string
    to_time?: string
    q?: string
  } = {}) => {
    const qs = new URLSearchParams()
    qs.set('page', String(params.page ?? 1))
    qs.set('page_size', String(params.page_size ?? 50))
    if (params.kind) qs.set('kind', params.kind)
    if (params.status) qs.set('status', params.status)
    if (params.user_id) qs.set('user_id', params.user_id)
    if (params.from_time) qs.set('from_time', params.from_time)
    if (params.to_time) qs.set('to_time', params.to_time)
    if (params.q) qs.set('q', params.q)
    return api.get<AdminSessionListResponse>(
      `/workbench/admin/sessions?${qs.toString()}`,
    ).then(res => res.data)
  },
  stats: () => api.get<SessionStats>('/workbench/admin/sessions/stats').then(res => res.data),
  messages: (sessionId: string, page = 1, pageSize = 50) =>
    api.get<SessionMessagesResponse>(
      `/workbench/admin/sessions/${sessionId}/messages?page=${page}&page_size=${pageSize}`,
    ).then(res => res.data),
  delete: (sessionId: string) =>
    api.delete<{ deleted: boolean }>(`/workbench/admin/sessions/${sessionId}`).then(res => res.data),
}

// ── 日志审计（Agent Trace）──────────────────────────────────

/** span 的类型决定详情怎么取：llm 走 llm-calls，其余走 runs/{run_id}/spans。 */
export type TraceSpanKind = 'message' | 'thinking' | 'tool' | 'llm' | 'step' | 'event'

/**
 * 一次模型调用是怎么归到这个会话的。
 * exact     引擎带回了会话键，一一对应
 * inferred  按实例 + 轮次时间区间推断，当时该实例只有这一路在跑
 * ambiguous 同上，但当时该实例有多路在跑，谁都可能是它
 */
export type TraceAttribution = 'exact' | 'inferred' | 'ambiguous'

export interface TraceSpan {
  id: string
  kind: TraceSpanKind
  title: string
  status: 'ok' | 'error' | 'running' | 'unknown'
  started_at: string | null
  duration_ms: number | null
  detail: Record<string, unknown>
}

export interface TraceRun {
  run_id: string
  index: number
  goal: string | null
  trigger: string
  status: string
  stop_reason: string | null
  model: string | null
  started_at: string | null
  finished_at: string | null
  api_calls: number
  failed_calls: number
  tokens: { input: number; output: number; cached: number }
  spans: TraceSpan[]
}

export interface TraceSessionRow {
  session_id: string
  title: string
  kind: string
  status: string
  user_id: string
  user_name: string | null
  instance_id: string | null
  instance_display_name: string | null
  runtime: string | null
  /** false = 该引擎还没接会话透传，调用靠推断归位；不等于「没有调用」 */
  session_trace_supported: boolean
  run_count: number
  api_calls: number
  /** api_calls 里有多少条是推断来的（非 exact），用来判断这行数字要不要打折看 */
  inferred_calls: number
  failed_calls: number
  total_duration_ms: number
  total_tokens: number
  models: string[]
  created_at: string | null
  last_message_at: string | null
}

export interface TraceSessionDetail {
  session_id: string
  title: string
  kind: string
  runtime: string | null
  session_trace_supported: boolean
  runs: TraceRun[]
  unassigned_calls: TraceSpan[]
}

export interface TraceStats {
  sessions: number
  api_calls: number
  failed_calls: number
  models: number
  /** 带会话键、精确归位的调用数；其余靠实例 + 轮次时间区间推断 */
  exact_calls: number
  /** 会话键与实例都没有，推断也无从下手（平台自身的推理本就没有会话） */
  unattributable_calls: number
}

export interface LlmCallDetail {
  call_id: string
  session_key: string | null
  engine_trace_id: string | null
  provider: string | null
  model: string | null
  request_path: string | null
  is_stream: boolean
  status_code: number | null
  latency_ms: number | null
  error_message: string | null
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  created_at: string | null
  request_body: string | null
  response_body: string | null
  request_body_sha256: string | null
  response_body_sha256: string | null
  body_truncated: boolean
  /** 原文过了保留期被清空但指纹还在 —— 与「当时就没存」是两回事 */
  body_purged: boolean
}

export const agentTraceApi = {
  list: (params: {
    page?: number
    page_size?: number
    keyword?: string
    user_id?: string
    instance_id?: string
    failed_only?: boolean
    start_at?: string
    end_at?: string
  } = {}) => {
    const qs = new URLSearchParams()
    qs.set('page', String(params.page ?? 1))
    qs.set('page_size', String(params.page_size ?? 20))
    if (params.keyword) qs.set('keyword', params.keyword)
    if (params.user_id) qs.set('user_id', params.user_id)
    if (params.instance_id) qs.set('instance_id', params.instance_id)
    if (params.failed_only) qs.set('failed_only', 'true')
    if (params.start_at) qs.set('start_at', params.start_at)
    if (params.end_at) qs.set('end_at', params.end_at)
    return api.get<{
      items: TraceSessionRow[]
      total: number
      page: number
      page_size: number
    }>(`/workbench/admin/traces?${qs.toString()}`).then(res => res.data)
  },
  stats: () => api.get<TraceStats>('/workbench/admin/traces/stats').then(res => res.data),
  session: (sessionId: string) =>
    api.get<TraceSessionDetail>(`/workbench/admin/traces/${sessionId}`).then(res => res.data),
  llmCall: (callId: string) =>
    api.get<LlmCallDetail>(`/workbench/admin/traces/llm-calls/${callId}`).then(res => res.data),
  span: (runId: string, spanId: string) =>
    api.get<{ span_id: string; type: string; payload: unknown; ts?: string | null }>(
      `/workbench/admin/traces/runs/${runId}/spans/${spanId}`,
    ).then(res => res.data),
}
