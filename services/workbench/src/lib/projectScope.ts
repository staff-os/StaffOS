// projectScope.ts — 当前项目作用域（工作空间）。
//
// 工作台的一切资源查询都跟随这里的值：lib/api 会把它作为 X-Project-Id 请求头
// 注入每个请求，后端据此过滤智能体、知识库、会话、案例。不带请求头的调用维持
// 组织级可见性，所以 portal（另一套 axios）不受影响。
//
// 存 sessionStorage 与 uiState 同理：按标签页隔离，刷新可恢复、多开互不覆盖。
// 独立于 store 存放，避免 lib/api → store → lib/api 的循环引用。
const KEY = 'agentos_project_scope'

let cached: string | null | undefined

/** 当前作用域项目 id；未选择时返回 null（后端按组织级可见性响应）。 */
export function getCurrentProjectId(): string | null {
  if (cached !== undefined) return cached
  try {
    cached = sessionStorage.getItem(KEY) || null
  } catch {
    cached = null
  }
  return cached
}

/** 写入作用域。传 null 清除。写失败（无痕模式 / 配额）只丢持久化，内存态仍生效。 */
export function setCurrentProjectId(id: string | null): void {
  cached = id
  try {
    if (id) sessionStorage.setItem(KEY, id)
    else sessionStorage.removeItem(KEY)
  } catch {
    /* ignore */
  }
}
