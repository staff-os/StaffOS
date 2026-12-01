import type { Agent } from '../data'

/**
 * 通用助手的**占位**员工卡。
 *
 * 通用助手现在是一个真实的内置实例（后端 `services/builtin_agents.py` 下发），
 * 左栏与对话页都按 `/instances` 里那一条渲染 —— 认的是 `is_general_assistant`
 * 这个标志位，不是这里的 id。本常量只在两种情况下还用得上：
 *
 * 1. **实例列表还没到手 / 助手还没下发完**：界面处处需要一个 Agent 视图模型
 *    （头像、名字、气泡头），拿它兜住，总比空白强；
 * 2. **历史数据的读兼容**：`__dispatcher__` 是后端 `DISPATCHER_SENDER_ID`，早期的
 *    群消息与 dispatch 会话都用它落过库，渲染分支不能删。
 *
 * `name` 必须与后端 `dispatch/orchestrator.py` 的 `DISPATCHER` 一致 —— 换人事件的
 * `from` 用的是那个名字，两边不一致会在同一条流里出现两个「通用助手」。
 */
export const DISPATCHER_AGENT: Agent = {
  id: '__dispatcher__',
  name: '通用助手',
  tagline: '统一工作入口',
  icon: 'Sparkle',
  bg: '#e6edec',
  fg: '#324643',
  desc: '简单的事自己办完，需要专业能力时把对的人拉齐',
  isGeneralAssistant: true,
  builtin: [],
  tasks: [],
}

/**
 * 当前该用哪张卡来代表通用助手：优先真实实例，取不到时回退占位。
 *
 * 「取不到」是常态而非异常 —— 实例列表是异步拉的，助手也可能还在下发中。
 */
export function resolveDispatcher(agents: Agent[]): Agent {
  return agents.find((a) => a.isGeneralAssistant) || DISPATCHER_AGENT
}

/** 这条会话/这个 id 是不是通用助手（含历史占位）。 */
export function isDispatcherId(id: string | null | undefined, agents: Agent[]): boolean {
  if (!id) return false
  if (id === DISPATCHER_AGENT.id) return true
  return agents.some((a) => a.id === id && a.isGeneralAssistant)
}
