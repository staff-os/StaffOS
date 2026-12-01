// adapters.ts — 把现有 workbench 后端数据映射为 AgentOS 视图模型。
// 复用 useWorkbenchStore / useAgentRunStore / composeItems / useSessionArtifacts，
// 渲染层仍用 AgentOS 组件，不引入 assistant-ui。
import type { BindableInstance, WorkbenchSession } from '@/store/workbench'
import type { AgentRun, ToolCall } from '@/store/agentRun'
import type { Artifact as RunArtifact, PlanStep } from '@/lib/agent-events'
import type { Agent, Conversation, Skill, SideTask, Artifact as VmArtifact } from './data'
import { DISPATCHER_AGENT } from './dispatch/dispatcher'
import type { IconName } from './icons'
import type { WorkspaceListItem, WsAgentBrief } from './teamsStore'

/** 团队视图模型——成员直接携带 Agent，避免页面再做 id 解析。 */
export interface TeamVm {
  id: string
  name: string
  desc: string
  role: string
  members: Agent[]
  memberCount: number
  /** 群聊负责人（TL）的实例 id；无 @ 时由其回复。 */
  coordinatorId: string | null
  /** 最后一条消息的时间（ISO 字符串），用于侧边栏统一排序。 */
  lastMessageAt: string | null
  /** 群创建时间（ISO 字符串）。还没有消息时靠它兜底排序，新建的群不会掉到列表最后。 */
  createdAt?: string | null
}

/** 后端 SkillOption（workbench.ts 内部类型，未导出，这里按契约重声明）。 */
export interface SkillOption {
  slug: string
  name: string
  description?: string
  category?: string
}

// 近单色头像底色（沿用设计稿的克制色板），按 id 稳定取色。
const TINTS: { bg: string; fg: string }[] = [
  { bg: '#e7eaf0', fg: '#2a3340' },
  { bg: '#e9ece9', fg: '#33402f' },
  { bg: '#efece6', fg: '#473f33' },
  { bg: '#ece8ef', fg: '#3e3447' },
  { bg: '#e6edec', fg: '#324643' },
]
function tintFor(id: string): { bg: string; fg: string } {
  let h = 0
  for (let i = 0; i < id.length; i++) h = (h * 31 + id.charCodeAt(i)) >>> 0
  return TINTS[h % TINTS.length]
}

/** BindableInstance（AI 员工实例）→ AgentOS 的 Agent 视图模型。 */
export function instanceToAgent(inst: BindableInstance): Agent {
  const tint = tintFor(inst.id)
  return {
    id: inst.id,
    name: inst.display_name || inst.name,
    tagline: inst.description || inst.runtime || 'AI 员工',
    icon: 'Agent',
    bg: inst.theme_color || tint.bg,
    fg: tint.fg,
    avatarUrl: inst.avatar_url || undefined,
    desc: inst.agent_description || inst.description || '',
    style: inst.style || undefined,
    readOnly: inst.my_role === 'guest',
    shared: inst.shared === true,
    autoDispatch: inst.auto_dispatch_enabled === true,
    role: inst.my_role ?? undefined,
    runtime: inst.runtime,
    isBuiltin: inst.is_builtin === true,
    isGeneralAssistant: inst.is_general_assistant === true,
    online: inst.tunnel_connected === true,
    builtin: [],
    tasks: [],
  }
}

/**
 * 会话自带的员工身份快照 → Agent。对话页兜底用：只要打开着一条会话，就必须画得
 * 出对话方，否则整个 ChatView 连同底部输入框会一起被换成「请选择一个任务」的空
 * 状态，用户被困在半截对话里，连报错都看不到。实例列表查不到绑定员工的情形是真
 * 实存在的 —— 列表尚未拉回、员工被移出可见范围、项目作用域变了、会话本身还没进
 * 到最近 50 条列表里。会话响应里的 instance_* 快照正是为这种时候准备的。
 */
export function sessionToFallbackAgent(s?: WorkbenchSession | null): Agent {
  const seed = s?.instance_id || s?.id || 'unknown'
  const tint = tintFor(seed)
  return {
    id: s?.instance_id || '',
    name: s?.instance_display_name || 'AI 员工',
    tagline: 'AI 员工',
    icon: 'Agent',
    bg: s?.instance_theme_color || tint.bg,
    fg: tint.fg,
    avatarUrl: s?.instance_avatar_url || undefined,
    desc: '',
    builtin: [],
    tasks: [],
  }
}

/** WorkspaceAgent（AgentBrief）→ Agent 视图模型；优先复用实例列表里的真实头像。 */
export function agentBriefToAgent(b: WsAgentBrief, byId: Map<string, Agent>): Agent {
  const real = byId.get(b.instance_id)
  if (real) return real
  const tint = tintFor(b.instance_id)
  return {
    id: b.instance_id,
    name: b.display_name || b.name,
    tagline: b.label || b.status || 'AI 员工',
    icon: 'Agent',
    bg: tint.bg,
    fg: tint.fg,
    desc: '',
    builtin: [],
    tasks: [],
  }
}

/** WorkspaceListItem（工作区）→ TeamVm。 */
export function workspaceToTeam(ws: WorkspaceListItem, byId: Map<string, Agent>): TeamVm {
  return {
    id: ws.id,
    name: ws.name,
    desc: ws.description,
    role: '',
    members: ws.agents.map((b) => agentBriefToAgent(b, byId)),
    memberCount: ws.agent_count || ws.agents.length,
    coordinatorId: ws.coordinator_instance_id ?? null,
    lastMessageAt: ws.last_message_at ?? null,
    createdAt: ws.created_at || null,
  }
}

/** WorkbenchSession → AgentOS 的 Conversation 视图模型。 */
export function sessionToConversation(s: WorkbenchSession): Conversation {
  return {
    id: s.id,
    // 任务会话不绑实例，先落到 `__dispatcher__` 占位；侧栏拿到通用助手的真实实例后
    // 会把它改挂到那个 id 上（见 rail.tsx 的分组）。取不到实例时占位仍然兜住，
    // 否则按员工分组会把整条会话丢掉。
    agent: s.instance_id || (s.kind === 'dispatch' ? DISPATCHER_AGENT.id : ''),
    title: s.title || '新任务',
    last: s.last_message_preview || '暂无消息',
    time: fmtTime(s.last_message_at || s.created_at),
    dispatch: s.kind === 'dispatch',
    groupWorkspaceId: s.group_workspace_id ?? null,
    lastMessageAt: s.last_message_at ?? null,
    createdAt: s.created_at || null,
    running: s.running ?? false,
  }
}

const SKILL_ICONS: Record<string, IconName> = {
  网页搜索: 'Globe',
  终端命令: 'Terminal',
  代码执行: 'Code',
  文件读写: 'Folder',
  数据库查询: 'Server',
  邮件收发: 'Mail',
  图像生成: 'Image',
}
/** 技能名 → 展示图标（未命中回退通用插件图标）。 */
export function skillIcon(name: string): IconName {
  return SKILL_ICONS[name] || 'Plugin'
}
/** 后端技能 → AgentOS 的 Skill 视图模型（全局开关后端无对应，置 on=false 仅作目录展示）。 */
export function skillOptionToSkill(s: SkillOption): Skill {
  return {
    id: s.slug,
    name: s.name,
    icon: SKILL_ICONS[s.name] || 'Plugin',
    desc: s.description || s.category || '',
    on: false,
  }
}

const STEP_STATE: Record<PlanStep['status'], SideTask['state']> = {
  pending: 'queued',
  running: 'running',
  done: 'done',
  failed: 'done',
  skipped: 'done',
}
/** run.plan 的步骤 → 右侧任务卡视图模型。 */
export function planStepToSideTask(step: PlanStep): SideTask {
  const state = STEP_STATE[step.status] ?? 'queued'
  return {
    id: step.id,
    title: step.title,
    state,
    pct: state === 'done' ? 100 : state === 'running' ? 60 : 0,
    time: state === 'running' ? '进行中' : state === 'queued' ? '排队中' : '已完成',
    meta: step.summary || (step.estimated_seconds ? `预计 ${step.estimated_seconds}s` : ''),
  }
}

/** 一轮 run → 右侧面板的主任务节点。
 *
 * 主任务只能是用户输入直接相关的那件事（``run.goal``），智能体自己的拆解（调度器
 * 的三步骨架、agent 的计划）收进 ``children``。这里不能直接铺 ``run.plan``：那是
 * 平台的内部步骤，铺在顶层会让用户以为自己提了三个任务。 */
export function runToRootTask(run: AgentRun): SideTask {
  const children = run.plan.map(planStepToSideTask)
  const live =
    run.status === 'pending' || run.status === 'planning' ||
    run.status === 'running' || run.status === 'paused'
  const state: SideTask['state'] = live ? 'running' : 'done'
  const doneCount = children.filter((c) => c.state === 'done').length
  return {
    id: run.id,
    title: run.goal || '本轮任务',
    state,
    // 没有子步骤时进度只能按 run 自身状态给，不然进行中的任务恒为 0%
    pct: state === 'done'
      ? 100
      : children.length > 0
        ? Math.round((doneCount / children.length) * 100)
        : 60,
    time: live ? '进行中' : run.status === 'failed' ? '已结束' : '已完成',
    meta: children.length > 0
      ? `${doneCount}/${children.length} 步`
      : (run.final_summary || ''),
    children,
  }
}

const ARTIFACT_KIND: Record<string, VmArtifact['kind']> = {
  markdown: 'doc',
  json: 'doc',
  html: 'doc',
  table: 'sheet',
  chart: 'sheet',
  image: 'image',
  file: 'doc',
}
const ARTIFACT_ICON: Record<VmArtifact['kind'], IconName> = {
  doc: 'Doc',
  sheet: 'File',
  image: 'Image',
}
/** run 产物 → 右侧产物卡视图模型。 */
export function runArtifactToVm(a: RunArtifact): VmArtifact {
  const kind = ARTIFACT_KIND[a.kind] || 'doc'
  const preview =
    typeof a.content === 'string'
      ? a.content
      : a.content != null
        ? JSON.stringify(a.content, null, 2)
        : ''
  return {
    id: a.id,
    title: a.name,
    kind,
    icon: ARTIFACT_ICON[kind],
    meta: [a.mime_type, a.size != null ? fmtBytes(a.size) : null].filter(Boolean).join(' · ') || a.kind,
    preview,
    href: a.url ?? undefined,
  }
}

/** 工具调用 → 对话气泡里的工具 pill 文案/状态。 */
export function toolCallLabel(tc: ToolCall): { name: string; detail: string; state: 'done' | 'running' } {
  return {
    name: tc.name,
    detail: tc.progress_message || (tc.latency_ms != null ? `${tc.latency_ms}ms` : '调用中…'),
    state: tc.status === 'running' ? 'running' : 'done',
  }
}

/** 会话是否仍在运行（用于禁用发送/显示中止）。 */
export function runIsActive(run: AgentRun | undefined): boolean {
  return !!run && (run.status === 'running' || run.status === 'planning' || run.status === 'pending')
}

// ── 小工具 ──────────────────────────────────────────────────────
export function fmtBytes(b: number): string {
  if (b < 1024) return b + ' B'
  if (b < 1024 * 1024) return (b / 1024).toFixed(0) + ' KB'
  return (b / 1024 / 1024).toFixed(1) + ' MB'
}

export function fmtTime(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const now = new Date()
  const sameDay = d.toDateString() === now.toDateString()
  if (sameDay) return d.toTimeString().slice(0, 5)
  const yest = new Date(now)
  yest.setDate(now.getDate() - 1)
  if (d.toDateString() === yest.toDateString()) return '昨天'
  return `${d.getMonth() + 1}/${d.getDate()}`
}
