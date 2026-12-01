// useAgentos.ts — 把现有 workbench store 暴露为 AgentOS 视图模型的选择器 hooks，
// 以及首屏鉴权 + 数据引导。逻辑对齐 views/WorkbenchPage.tsx。
import { useEffect, useMemo, useState } from 'react'
import { useStreamingForCurrent, useWorkbenchStore, type WorkbenchStatus } from '@/store/workbench'
import { useAgentRunStore } from '@/store/agentRun'
import { composeItems, type WBItem } from '@/runtime/convert'
import { bootstrapDevToken, getToken, redirectToLogin } from '@/lib/auth'
import { api } from '@/lib/api'
import {
  effectiveModel,
  effectiveSkillSlugs,
} from '@/store/workbench'
import {
  fmtBytes,
  instanceToAgent,
  runArtifactToVm,
  runToRootTask,
  sessionToConversation,
  skillIcon,
  skillOptionToSkill,
  workspaceToTeam,
  type SkillOption,
  type TeamVm,
} from './adapters'
import { useTeamsStore } from './teamsStore'
import type { Agent, Conversation, PluginPick, ModelOption, Skill, SideFile, SideTask, Artifact as VmArtifact } from './data'

/**
 * 拉取工作台的数据（会话/实例/当前用户/技能/团队）。
 * 首屏引导与「从 portal 切回工作台」的激活刷新共用：iframe 常驻后不再靠重新挂载
 * 顺带刷新，用户在 portal 里增删的 AI 员工需要在这里补上。
 */
export async function refreshWorkbenchData(): Promise<void> {
  const wb = useWorkbenchStore.getState()
  await Promise.all([
    wb.fetchSessions(),
    wb.fetchAvailableInstances(),
    wb.fetchCurrentUser(),
    wb.fetchAvailableModels(),
    wb.fetchAvailableKbs(),
    wb.fetchAvailableSkills(),
    useTeamsStore.getState().fetchTeams(),
  ])
}

/** 首屏：鉴权 + 拉取状态/会话/实例/技能/模型，返回加载态。 */
export function useAgentosBootstrap(): { booted: boolean; status: WorkbenchStatus } {
  const status = useWorkbenchStore((s) => s.workbenchStatus)
  const [booted, setBooted] = useState(false)
  useEffect(() => {
    bootstrapDevToken()
    if (!getToken()) {
      redirectToLogin()
      return
    }
    void (async () => {
      const st = await useWorkbenchStore.getState().fetchStatus()
      if (st === 'ready') {
        await refreshWorkbenchData()
        // 不自动切到已有会话：默认停留在「新消息」页，避免首次发送落入旧会话
        // （旧实现的 switchSession 会异步置回 currentSessionId，与新建会话竞态）。
        // 例外是 uiState 存档的显式恢复，由 AgentOSApp 在 booted 后处理。
      }
      setBooted(true)
    })()
  }, [])
  return { booted, status }
}

/** 全部 AI 员工实例 → Agent[]（带上「现在能不能对话」）。 */
export function useAgents(): Agent[] {
  const instances = useWorkbenchStore((s) => s.availableInstances)
  const statuses = useWorkbenchStore((s) => s.instanceStatuses)
  return useMemo(
    () => instances.map((i) => ({ ...instanceToAgent(i), availability: statuses[i.id] ?? 'unknown' })),
    [instances, statuses],
  )
}

/**
 * 列表页的状态点轮询。挂在 AgentOSApp 一处，全站列表共用同一份结果 ——
 * 每个列表各自轮询会把这条接口按屏幕数量放大。
 *
 * 20s 一轮：状态点是给人扫一眼用的，不是发送前的把关（那道关在 composer 的
 * pollInstanceConnection 上，节奏快得多）。页面切回前台立刻补一轮，免得挂了
 * 一夜的标签页醒来还挂着昨天的绿点。
 */
export function useAgentStatusPolling(enabled: boolean): void {
  useEffect(() => {
    if (!enabled) return
    let stopped = false
    const tick = () => {
      if (stopped || document.hidden) return
      void useWorkbenchStore.getState().fetchInstanceStatuses()
    }
    tick()
    const timer = setInterval(tick, 20_000)
    const onVisible = () => { if (!document.hidden) tick() }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      stopped = true
      clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [enabled])
}

/**
 * 有任务在跑时，定期把会话列表拉一遍。
 *
 * 会话的 running 位是后端按 run 状态算的，只随列表下来 —— 不主动再拉，跑完的任务
 * 会一直挂着「执行中」，直到用户下次发消息或切回工作台。本端自己发起的那条流不靠
 * 它（收尾时就刷了列表），这里管的是刷新后接手的、以及别处发起的那些。
 *
 * 与状态点轮询同频 20s，且只在确实有任务在跑时才发请求：闲着的时候一个都不发。
 */
export function useRunningSessionsPolling(enabled: boolean): void {
  const anyRunning = useWorkbenchStore((s) => s.sessions.some((x) => x.running))
  useEffect(() => {
    if (!enabled || !anyRunning) return
    let stopped = false
    const tick = () => {
      if (stopped || document.hidden) return
      void useWorkbenchStore.getState().fetchSessions()
    }
    const timer = setInterval(tick, 20_000)
    const onVisible = () => { if (!document.hidden) tick() }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      stopped = true
      clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [enabled, anyRunning])
}

export function useAgentById(id: string | null | undefined): Agent | undefined {
  const agents = useAgents()
  return useMemo(() => (id ? agents.find((a) => a.id === id) : undefined), [agents, id])
}

/** 工作区（团队）列表 → TeamVm[]，成员头像复用实例列表。 */
export function useTeams(): TeamVm[] {
  const teams = useTeamsStore((s) => s.teams)
  const agents = useAgents()
  return useMemo(() => {
    const byId = new Map(agents.map((a) => [a.id, a]))
    return teams.map((w) => workspaceToTeam(w, byId))
  }, [teams, agents])
}

/** 会话列表 → Conversation[]。 */
export function useConversations(): Conversation[] {
  const sessions = useWorkbenchStore((s) => s.sessions)
  return useMemo(() => sessions.map(sessionToConversation), [sessions])
}

/** 技能目录 → Skill[]。 */
export function useSkills(): Skill[] {
  const skills = useWorkbenchStore((s) => s.availableSkills)
  return useMemo(() => (skills as SkillOption[]).map(skillOptionToSkill), [skills])
}

/** 当前会话的有序对话项（复用 composeItems）。 */
export function useChatItems(): WBItem[] {
  const messages = useWorkbenchStore((s) => s.messages)
  const sessionRunIds = useWorkbenchStore((s) => s.sessionRunIds)
  const currentRunId = useWorkbenchStore((s) => s.currentRunId)
  const runs = useAgentRunStore((s) => s.runs)
  // 流式状态按会话记账。仅当正在查看的会话有在跑的流时才显示「等待中」占位气泡，
  // 否则切到其他会话会误显示「智能体正在输出」。
  const streamingForCurrent = useStreamingForCurrent()
  return useMemo(
    () => composeItems({ messages, runs, sessionRunIds, currentRunId, isStreaming: streamingForCurrent }),
    [messages, runs, sessionRunIds, currentRunId, streamingForCurrent],
  )
}

/** 右侧面板：任务（会话内每轮一个主任务，子步骤挂在下面）、产物（本次会话聚合）、
 *  文件（消息附件）。 */
export function useSidePanel(): { tasks: SideTask[]; artifacts: VmArtifact[]; files: SideFile[] } {
  const currentRunId = useWorkbenchStore((s) => s.currentRunId)
  const sessionRunIds = useWorkbenchStore((s) => s.sessionRunIds)
  const messages = useWorkbenchStore((s) => s.messages)
  const sandboxFiles = useWorkbenchStore((s) => s.sandboxFiles)
  const currentSessionId = useWorkbenchStore((s) => s.currentSessionId)
  const runs = useAgentRunStore((s) => s.runs)
  return useMemo(() => {
    const orderedIds = [...sessionRunIds, ...(currentRunId ? [currentRunId] : [])]
    // tasks: 一轮 run = 一个主任务（标题就是用户说的那句话），智能体的拆解收进
    // children。会话内每一轮都列出来，用户回头能看到自己提过什么。
    const tseen = new Set<string>()
    const tasks: SideTask[] = []
    for (const id of orderedIds) {
      const r = runs[id]
      if (!r || tseen.has(id)) continue
      tseen.add(id)
      tasks.push(runToRootTask(r))
    }
    // artifacts: 跨本次会话 runs 去重聚合；其中文件型产物同时进入「文件」列表
    const seen = new Set<string>()
    const artifacts: VmArtifact[] = []
    const fseen = new Set<string>()
    const files: SideFile[] = []
    for (const id of orderedIds) {
      const r = runs[id]
      if (!r) continue
      for (const a of r.artifacts) {
        if (seen.has(a.id)) continue
        seen.add(a.id)
        artifacts.push(runArtifactToVm(a))
        if (a.kind === 'file' && !fseen.has(a.id)) {
          fseen.add(a.id)
          files.push({
            id: a.id,
            name: a.name,
            size: a.size != null ? fmtBytes(a.size) : '',
            type: (a.name.split('.').pop() || '').toUpperCase(),
            by: 'AI助手',
            href: a.url ?? undefined,
          })
        }
      }
    }
    // files: 叠加沙箱里 agent 生成的文件（产物事件覆盖不到 exec 写出的文件）。
    // id 与文件型产物一致（file:<relpath>），借 fseen 与产物自然去重。
    for (const sf of sandboxFiles) {
      const id = `file:${sf.path}`
      if (fseen.has(id)) continue
      fseen.add(id)
      files.push({
        id,
        name: sf.name,
        size: sf.size != null ? fmtBytes(sf.size) : '',
        type: (sf.name.split('.').pop() || '').toUpperCase(),
        by: 'AI助手',
        href: currentSessionId
          ? `/workbench/files/download?session_id=${encodeURIComponent(currentSessionId)}` +
            `&path=${encodeURIComponent(sf.path)}`
          : undefined,
      })
    }
    // files: 叠加消息附件
    for (const m of messages) {
      if (!m.files) continue
      for (const f of m.files) {
        if (fseen.has(f.id)) continue
        fseen.add(f.id)
        files.push({
          id: f.id,
          name: f.name,
          size: '',
          type: (f.name.split('.').pop() || '').toUpperCase(),
          by: m.sender_name,
        })
      }
    }
    return { tasks, artifacts, files }
  }, [runs, currentRunId, sessionRunIds, messages, sandboxFiles, currentSessionId])
}

/** 组织级模型清单（管理端「模型」页配的）→ Composer 的 ModelOption[]。
 *
 * 只有这一个来源：模型配置已收敛到组织级，智能体不再各存一份 provider-configs
 * ——那份配置与实际下发给引擎的模型口径对不上，是「选了 A 却在用 B」的成因。 */
export function useComposerModels(): ModelOption[] {
  const availableModels = useWorkbenchStore((s) => s.availableModels)
  return useMemo(
    () => availableModels.map((m) => ({
      id: m.model, name: m.model, desc: m.provider, tag: m.is_default ? '默认' : '',
    })),
    [availableModels],
  )
}

/**
 * 支持「按会话切模型」的工作引擎。
 *
 * 只有 dataagent 做得到：它的 bridge 会在发消息前按会话下发本轮指定的模型
 * （`provisioner.ts::resolveSessionRuntime` + `runtimeConfig.ts`，不动引擎全局的
 * active provider）。openclaw 走的是本地 Gateway 的
 * `openclaw/main` 别名，qwenpaw / hermes 的模型在启动写配置时就定死了 —— 给它们摆一个
 * 能点的下拉，用户点了不会有任何变化。
 */
const MODEL_SWITCHABLE_RUNTIMES = new Set(['dataagent'])

/** 该员工的模型能否按会话切换；解析不到实例时按不能切处理（保守）。 */
export function useModelSwitchable(instanceId: string | null): boolean {
  const instances = useWorkbenchStore((s) => s.availableInstances)
  return useMemo(() => {
    const inst = instanceId ? instances.find((i) => i.id === instanceId) : undefined
    return !!inst && MODEL_SWITCHABLE_RUNTIMES.has(inst.runtime)
  }, [instances, instanceId])
}

/** 技能目录 → Composer 的 PluginPick[]（slug 作 id）。 */
export function usePluginCatalog(): PluginPick[] {
  const skills = useWorkbenchStore((s) => s.availableSkills)
  return useMemo(
    () => (skills as SkillOption[]).map((s) => ({ id: s.slug, name: s.name, icon: skillOptionToSkill(s).icon })),
    [skills],
  )
}

/** GET /instances/{id}/skills 返回项中此处用到的字段。 */
interface InstanceSkill {
  skill_name: string
  name: string
  /** hub / emerged 两种 type 都带这个字段（skill_service.get_instance_skills）。 */
  description?: string
}

/**
 * 指定智能体「已安装且已启用」的技能 → Composer 的 PluginPick[]。
 * 与智能体编辑页「技能」标签同源（GET /instances/{id}/skills + /skills-config），
 * 避免与全局技能市场目录（availableSkills）口径不一致导致数量对不上。
 */
export function useAgentEnabledSkills(agentId: string | null): PluginPick[] {
  const [picks, setPicks] = useState<PluginPick[]>([])
  useEffect(() => {
    if (!agentId) {
      setPicks([])
      return
    }
    let alive = true
    void (async () => {
      try {
        const [s, c] = await Promise.all([
          api.get<InstanceSkill[]>(`/instances/${agentId}/skills`),
          api.get<{ disabled: string[] }>(`/instances/${agentId}/skills-config`),
        ])
        if (!alive) return
        const disabled = new Set(c.data?.disabled ?? [])
        setPicks(
          (s.data ?? [])
            .filter((it) => !disabled.has(it.skill_name))
            .map((it) => ({
              id: it.skill_name,
              name: it.name || it.skill_name,
              icon: skillIcon(it.name),
              desc: it.description || undefined,
            })),
        )
      } catch {
        if (alive) setPicks([])
      }
    })()
    return () => {
      alive = false
    }
  }, [agentId])
  return picks
}

/** GET /instances/{id}/commands 的响应。 */
export interface EngineCommands {
  /**
   * 引擎自己解析斜杠命令。真 = 命令原样透传给引擎；假 = 引擎没有这条通路，
   * 输入框退回平台侧的兜底展开。
   */
  native: boolean
  commands: { name: string; description: string; category: string }[]
}

const NO_ENGINE_COMMANDS: EngineCommands = { native: false, commands: [] }

/**
 * 引擎自报的斜杠命令。
 *
 * 命令清单只能向引擎要：QwenPaw 的命令除内置那批外，插件与 mode 还会在 workspace
 * bootstrap 时往注册表里动态加，平台硬编码一份永远追不上；而且平台编的名字会与引擎
 * 原生命令撞名 —— 同名却被前端吃掉，用户以为清了上下文，引擎侧其实一动没动。
 *
 * 拿不到就是 `native: false`，输入框走兜底，不报错打扰用户。
 */
export function useAgentCommands(
  agentId: string | null,
  sessionId: string | null,
): EngineCommands {
  const [state, setState] = useState<EngineCommands>(NO_ENGINE_COMMANDS)
  useEffect(() => {
    if (!agentId) {
      setState(NO_ENGINE_COMMANDS)
      return
    }
    let alive = true
    void (async () => {
      try {
        const q = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : ''
        const r = await api.get<EngineCommands>(`/instances/${agentId}/commands${q}`)
        if (!alive) return
        setState({
          native: !!r.data?.native,
          commands: Array.isArray(r.data?.commands) ? r.data.commands : [],
        })
      } catch {
        if (alive) setState(NO_ENGINE_COMMANDS)
      }
    })()
    return () => {
      alive = false
    }
  }, [agentId, sessionId])
  return state
}

/** 当前生效的模型 / 技能（pending 或会话级）。 */
export function useEffectiveModel(): string {
  return useWorkbenchStore((s) => effectiveModel(s)) ?? ''
}
export function useEffectiveSkillSlugs(): string[] {
  return useWorkbenchStore(effectiveSkillSlugs)
}
