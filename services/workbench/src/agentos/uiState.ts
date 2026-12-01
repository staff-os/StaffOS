// uiState.ts — 工作台 UI 位置的会话级存档（当前视图 / 打开的对话 / 选中的员工与群组）。
//
// 存 sessionStorage 而非内存：整页刷新会重建 React 应用，届时内存态全丢。
// sessionStorage 按标签页隔离，刷新可恢复、多开标签互不覆盖、关闭标签即清空 —— 与
// 「回到我刚才那个对话」的预期一致。
import type { View } from './rail'

const KEY = 'agentos_ui_state'

export interface AgentosUiState {
  view: View
  sessionId: string | null
  agentId: string | null
  teamId: string | null
  adminTab: string | null
}

const EMPTY: AgentosUiState = { view: 'new', sessionId: null, agentId: null, teamId: null, adminTab: null }

const VIEWS: View[] = ['new', 'chat', 'agents', 'market', 'knowledge', 'skills', 'channels', 'team', 'schedules', 'admin']

/** view → URL path 映射 */
const VIEW_TO_PATH: Record<View, string> = {
  new: '/',
  chat: '/chat',
  agents: '/agents',
  market: '/market',
  knowledge: '/knowledge',
  skills: '/skills',
  channels: '/channels',
  team: '/team',
  schedules: '/schedules',
  admin: '/admin',
}

/** URL path → view 映射（反向查表） */
const PATH_TO_VIEW: Record<string, View> = {}
for (const [v, p] of Object.entries(VIEW_TO_PATH)) {
  PATH_TO_VIEW[p] = v as View
}

/** view 转路径 */
export function viewToPath(view: View): string {
  return VIEW_TO_PATH[view] || '/'
}

/** 路径转 view，无法识别时返回 'new' */
export function pathToView(path: string): View {
  return PATH_TO_VIEW[path] || 'new'
}

function str(v: unknown): string | null {
  return typeof v === 'string' && v ? v : null
}

/** 读取存档；无存档 / 损坏 / 存储不可用时返回默认值。 */
export function loadUiState(): AgentosUiState {
  try {
    const raw = sessionStorage.getItem(KEY)
    if (!raw) return EMPTY
    const p = JSON.parse(raw) as Record<string, unknown>
    const view = VIEWS.includes(p.view as View) ? (p.view as View) : 'new'
    return {
      view,
      sessionId: str(p.sessionId),
      agentId: str(p.agentId),
      teamId: str(p.teamId),
      adminTab: str(p.adminTab),
    }
  } catch {
    return EMPTY
  }
}

/** 覆写存档。写失败（无痕模式 / 配额）静默忽略，持久化只是兜底能力。 */
export function saveUiState(state: AgentosUiState): void {
  try {
    sessionStorage.setItem(KEY, JSON.stringify(state))
  } catch {
    /* ignore */
  }
}

/** 清除存档。登录 / 切换账号时调用，确保新会话从首页开始。 */
export function clearUiState(): void {
  try {
    sessionStorage.removeItem(KEY)
  } catch {
    /* ignore */
  }
}
