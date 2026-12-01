// AgentOSApp.tsx — 根组件：状态、路由、弹窗，并把 AgentOS 壳层接到现有
// workbench 后端（鉴权引导、会话/实例、流式发送、模型/技能/附件）。
// 原型的 TweaksPanel 属于 claude.ai/design 编辑器外壳，已剔除；主题项固化为
// 设计默认值（accent=#2f5d50、layout=drawer）。
import { useEffect, useMemo, useState, useRef, type CSSProperties, type ReactNode } from 'react'
import './tokens.css'
import { effectiveEffort, isComposerBlocked, useStreamingForCurrent, useWorkbenchStore } from '@/store/workbench'
import { useTeamsStore } from './teamsStore'
import { Btn } from './primitives'
import { Rail, type View } from './rail'
import { Composer } from './composer'
import { ChatView, type ChatLayout } from './chat'
import { NewMessageView, AgentsView, SkillsView, ChannelsView } from './views'
import { GroupChatView } from './groupChat/GroupChatView'
import { ManageGroupModal } from './groupChat/ManageGroupModal'
import { AddMemberModal } from './modals'
import { NewAgentWizard } from './newAgent/NewAgentWizard'
import { ImportAgentWizard } from './importAgent/ImportAgentWizard'
import { DeleteAgentModal } from './deleteAgent/DeleteAgentModal'
import { CloneAgentModal } from './cloneAgent/CloneAgentModal'
import { AgentEditPanel, type Tab as AgentEditTab } from './agentEdit/AgentEditPanel'
import { MarketView } from './market/MarketView'
import {
  DispatchAssignmentCard,
  DispatchFallbackCard,
  DispatchGateCard,
} from './dispatch/DispatchCards'
import { isDispatcherId, resolveDispatcher } from './dispatch/dispatcher'
import type { TeamVm } from './adapters'
import { sessionToFallbackAgent } from './adapters'
import { SchedulesView } from '@/components/schedules/schedules-dialog'
import { downloadFile } from '@/lib/api'
import type { Agent } from './data'
import {
  useAgentById,
  useAgentosBootstrap,
  useAgents,
  useAgentStatusPolling,
  useRunningSessionsPolling,
  useChatItems,
  useComposerModels,
  useModelSwitchable,
  useAgentCommands,
  useAgentEnabledSkills,
  useEffectiveModel,
  useSidePanel,
  useTeams,
} from './useAgentos'
import { useSessionBackgroundTasks, usePushedRunWatch } from './useBackgroundTasks'
import { BackgroundTasksNotice } from './BackgroundTasksNotice'
import {
  buildEngineSlashCommands,
  buildSlashCommands,
  expandSlashMessage,
  shouldUseEngineCommands,
} from './slashCommands'
import { loadUiState, saveUiState, viewToPath, pathToView, type AgentosUiState } from './uiState'
import { AdminApp } from '@/admin/AdminApp'
import { useAuthStore } from '@/stores/auth'

// 设计默认值（对应 app.jsx 的 TWEAK_DEFAULTS）。
const ACCENT = '#2f5d50'
const CHAT_LAYOUT: ChatLayout = 'drawer'
const RAIL_TINT = true
const FONT_SCALE = 1

/**
 * 首帧的 UI 位置：优先从 URL 路径读取（支持直接访问 /agents 等），
 * 其余状态（sessionId、agentId 等）从 sessionStorage 存档恢复。
 * 必须同步算出（用于 useState 惰性初始化）—— 若先渲染成默认的「新任务」页再异步
 * 恢复，下面「为选定员工预备待发起会话」的 effect 会先跑一次 startNewConversation
 * （清空当前会话与 run 引用），与随后的会话恢复打架。
 */
function initialUiState(): AgentosUiState {
  const urlView = pathToView(window.location.pathname)
  const stored = loadUiState()
  return { ...stored, view: urlView }
}

function Centered({ children }: { children: ReactNode }) {
  return (
    <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--ink-500)', fontSize: 14 }}>
      {children}
    </div>
  )
}

export default function AgentOSApp() {
  const { booted, status } = useAgentosBootstrap()
  // 列表页的状态点：全站一份轮询，起点放在引导完成之后。
  useAgentStatusPolling(booted && status === 'ready')
  useRunningSessionsPolling(booted && status === 'ready')
  const agents = useAgents()
  const sessions = useWorkbenchStore((s) => s.sessions)
  const currentSessionId = useWorkbenchStore((s) => s.currentSessionId)
  const pendingInstanceId = useWorkbenchStore((s) => s.pendingInstanceId)
  const pendingFiles = useWorkbenchStore((s) => s.pendingFiles)
  const connectionStatus = useWorkbenchStore((s) => s.instanceConnectionStatus)
  const provisioning = status === 'provisioning'

  // AI 员工连上隧道前禁止输入：新建的员工要装技能、期间会多次重启，此时发出去的
  // 消息只会换回「消息未送达」。
  const composerBlocked = isComposerBlocked(connectionStatus)
  const blockedBusy = connectionStatus === 'connecting'
  const blockedHint = blockedBusy ? 'AI 员工学习中…' : 'AI 员工未连接，正在重连…'

  // 流式输出归属于发起它的会话。仅当正在查看该会话时，输入框才呈现「停止」态；
  // 切到其他会话时显示正常发送态，避免误显示为「正在输出」。
  const streamingForCurrent = useStreamingForCurrent()

  const chatItems = useChatItems()
  // 后台任务：横幅数据来自最后一条已收尾 run 的快照；只有确实有任务在跑时才去
  // 轮询自发汇报的 run（没有任务就不可能有汇报，平时零额外请求）。
  const backgroundTasks = useSessionBackgroundTasks()
  const side = useSidePanel()
  const models = useComposerModels()
  const model = useEffectiveModel()

  // routing / local UI（首帧位置来自 URL 路径 + sessionStorage 存档）
  const [initialUi] = useState(initialUiState)
  const [view, setView] = useState<View>(initialUi.view)
  // 后端报这条会话还有 run 没收尾，而本端并没有在流 —— 刷新页面之后就是这样，
  // 那一轮由后端的泵接着驱动，得靠轮询接手回来。
  const currentSessionRunning = useWorkbenchStore(
    (s) => !!s.sessions.find((x) => x.id === s.currentSessionId)?.running,
  )
  usePushedRunWatch(
    currentSessionId,
    (backgroundTasks.length > 0 || currentSessionRunning) && view === 'chat',
  )
  const [newAgent, setNewAgent] = useState<string>(initialUi.agentId ?? '')
  // 用户是否已经定下 AI 员工（含首帧自动选中通用助手）。存档里有 agentId 就说明
  // 定过，恢复后保持用户的选择。
  const [agentPicked, setAgentPicked] = useState(initialUi.agentId != null)
  const [activeTeam, setActiveTeam] = useState<string | null>(initialUi.teamId)
  // 管理端当前选中的系统设置页面 key。默认落在「运维概览」。
  const [adminTab, setAdminTab] = useState<string>(initialUi.adminTab ?? 'overview')
  // 存档恢复是否已尝试过。恢复完成前不落盘，否则会用引导期的空状态覆盖存档。
  const [uiRestored, setUiRestored] = useState(false)
  const [draft, setDraft] = useState('')
  // 工具审批档位随每次发送透传给引擎，存在 store 里而非此处的局部 state：
  // assistant-ui 的 onNew 也会调 sendMessage，那条路径读不到组件内的值。
  const perm = useWorkbenchStore((s) => s.approvalLevel)
  const setPerm = useWorkbenchStore((s) => s.setApprovalLevel)

  // modals
  const [memberModal, setMemberModal] = useState<{ open: boolean; base: string | null }>({ open: false, base: null })
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editInitialTab, setEditInitialTab] = useState<AgentEditTab | undefined>(undefined)
  const [newAgentModal, setNewAgentModal] = useState(false)
  const [importModal, setImportModal] = useState(false)
  const [deleteAgent, setDeleteAgent] = useState<Agent | null>(null)
  const [cloneAgent, setCloneAgent] = useState<Agent | null>(null)
  const [manageOpen, setManageOpen] = useState(false)
  // 管理 modal 实际操作的对象：由 GroupChatView 传入 resolvedTeam（临时群组时 ≠ sidebar 选中的 team）。
  const [manageTeam, setManageTeam] = useState<TeamVm | null>(null)
  // 存档恢复：会话数据就绪后，重新打开上次停留的对话。会话可能已被删除（或存档里
  // 停在尚未落库的待发起会话上），此时静默回落到「新任务」页。
  useEffect(() => {
    if (!booted || uiRestored) return
    if (initialUi.view === 'chat') {
      const wb = useWorkbenchStore.getState()
      const target = initialUi.sessionId
      if (target && wb.sessions.some((s) => s.id === target)) void wb.switchSession(target)
      else setView('new')
    }
    setUiRestored(true)
  }, [booted, uiRestored, initialUi])

  // 落盘：iframe 被销毁（整页刷新）后靠它回到原位置。
  useEffect(() => {
    if (!uiRestored) return
    saveUiState({
      view,
      sessionId: currentSessionId,
      // 只存用户手动选过的员工，否则恢复时 agentPicked 会锁死自动跟随组织默认的行为。
      agentId: agentPicked ? newAgent || null : null,
      teamId: activeTeam,
      adminTab: view === 'admin' ? adminTab : null,
    })
  }, [uiRestored, view, currentSessionId, newAgent, agentPicked, activeTeam, adminTab])

  // URL 同步：view 变化时更新地址栏，支持前进/后退和直接路径访问
  const skipPushRef = useRef(true)
  useEffect(() => {
    if (skipPushRef.current) {
      skipPushRef.current = false
      return
    }
    const path = viewToPath(view)
    if (window.location.pathname !== path) {
      window.history.pushState({ view }, '', path)
    }
  }, [view])

  // 浏览器前进/后退：根据 URL 路径更新 view
  useEffect(() => {
    const onPopState = () => {
      const v = pathToView(window.location.pathname)
      setView(v)
    }
    window.addEventListener('popstate', onPopState)
    return () => window.removeEventListener('popstate', onPopState)
  }, [])

  // 在「新消息」页为选定 AI 员工预备一个待发起会话（加载其模型/技能默认配置）
  useEffect(() => {
    if (view !== 'new' || !newAgent) return
    const wb = useWorkbenchStore.getState()
    if (wb.currentSessionId !== null || wb.pendingInstanceId !== newAgent) {
      wb.startNewConversation(newAgent)
    }
  }, [view, newAgent])

  // 新任务默认选择通用助手：页头始终有身份（不出现「先无人、后选人」的窗口跳动），
  // 用户仍可通过「切换 Agent」弹窗改选其他员工。
  const assistantId = agents.find((a) => a.isGeneralAssistant)?.id ?? null
  useEffect(() => {
    if (!booted || agentPicked || newAgent || !assistantId) return
    setNewAgent(assistantId)
    setAgentPicked(true)
  }, [booted, assistantId, agentPicked, newAgent])

  // 通用助手不是「一位可以单聊的员工」，而是统一工作入口：选中它时发送走调度链路
  // （分诊 → 自己做 / 建群拉人），而不是普通单聊。选了别的员工则照旧单聊。
  const isAssistantTarget = view === 'new' && !!assistantId && newAgent === assistantId
  // 任务会话不绑实例，对话对象是通用助手。
  const currentSession = currentSessionId
    ? sessions.find((s) => s.id === currentSessionId)
    : undefined
  const dispatchStarting = useWorkbenchStore((s) => s.dispatchStarting)
  const dispatchGate = useWorkbenchStore((s) => s.dispatchGate)
  const dispatchAssignment = useWorkbenchStore((s) => s.dispatchAssignment)
  const dispatchFallback = useWorkbenchStore((s) => s.dispatchFallback)
  const dispatchGroup = useWorkbenchStore((s) => s.dispatchGroup)
  // 首轮的 createSession 往返期间还没有会话可判 kind，先按调度会话渲染，否则会
  // 闪一下当前预选员工的脸。会话一旦存在就只认它的 kind —— 流还在跑时用户可能已
  // 经切到别人的单聊去了，那条会话不该被标成调度。
  const dispatchPending = dispatchStarting && !currentSession
  // 会话列表只拉第一页（50 条，按 last_message_at 排序），刚起的任务会话在这一轮
  // 落库之前可能不在里面 —— 那时 `currentSession` 查不到，但会话确实开着。不能因此
  // 退回单聊渲染：调度的几张卡都是按 sessionId 挂的，走单聊分支就没有地方摆，用户
  // 眼里就是「助手说要转交，然后什么都没发生」。卡认得出这条会话就按调度会话渲染。
  const dispatchCardHere =
    currentSessionId != null &&
    [dispatchGate, dispatchAssignment, dispatchFallback].some(
      (c) => c?.sessionId === currentSessionId,
    )
  const isDispatchChat =
    currentSession?.kind === 'dispatch' || dispatchPending || dispatchCardHere

  // 分派失败后的一键出路：绑定这位员工，把原目标当首条消息发出去。
  const handOffToAgent = (instanceId: string, text: string) => {
    const wb = useWorkbenchStore.getState()
    wb.clearDispatchFallback()
    setNewAgent(instanceId)
    setAgentPicked(true)
    wb.startNewConversation(instanceId)
    if (text) void wb.sendMessage(text)
    setView('chat')
  }

  const onSend = () => {
    // 引擎自己解析斜杠命令时**一个字都不能改**：QwenPaw 连 `/<技能名>` 都原生支持，
    // 会去读 SKILL.md 把技能正文注入上下文，平台改写成一句白话反而把这套绕开了。
    // 只有引擎不认斜杠时才展开成中文指令；认不出的 `/xxx` 两条路都原样透传。
    // 判断必须与面板用的是同一个 useEngineCommands：面板退回兜底、发送却按 native
    // 处理的话，用户选的技能命令会原样发出去，引擎当普通文本收下。
    // 它和 agentSkills 都声明在下面，闭包在点击时才求值，那时已就绪。
    const text = (useEngineCommands ? draft : expandSlashMessage(draft, agentSkills)).trim()
    if (!text) return
    // 任务会话不绑实例，没有「这位员工连没连上」可看：真正要干活的员工还没定下来。
    if (!isDispatchChat && composerBlocked) return
    // 只挡住「正在看的这个会话」重复发送 —— 此时按钮本就是停止态，走到这里说明是
    // 回车触发的。其他会话在跑不构成阻塞：后端按会话分队列，各流互不相干；用全局
    // 流式态守卫会让新会话的发送按钮看着能点却静默丢弃输入。
    if (view !== 'new' && streamingForCurrent) return
    setDraft('')
    const wb = useWorkbenchStore.getState()
    // 新任务页对着通用助手，或正在一条任务会话里追加下一轮 —— 都交给调度器
    if (isAssistantTarget || isDispatchChat) {
      if (dispatchStarting) return
      const from = view
      void wb.startDispatch(text).then((sid) => {
        // 连会话都没建起来（网络 / 鉴权）：把人和输入都放回原处，别留在空对话页上
        if (!sid) {
          setDraft(text)
          setView(from)
        }
      })
      if (view !== 'chat') setView('chat')
      return
    }
    if (view === 'new') {
      // 新消息页：始终发起一个全新会话，绝不落入当前打开的旧会话。
      if (wb.currentSessionId || wb.pendingInstanceId !== newAgent) wb.startNewConversation(newAgent)
      void wb.sendMessage(text)
      setView('chat')
    } else {
      void wb.sendMessage(text)
    }
  }

  // 「技能」面板中「去智能体技能页面管理」入口：跳转到当前上下文智能体的编辑页并直接打开「技能」标签。
  const openAgentSkills = (agentId: string | null) => {
    if (!agentId) return
    setEditInitialTab('skills')
    setEditingId(agentId)
    setView('agents')
  }

  // 当前对话绑定的 AI 员工
  const activeInstanceId = currentSessionId
    ? (sessions.find((s) => s.id === currentSessionId)?.instance_id ?? null)
    : pendingInstanceId
  // 输入框的上下文智能体：新消息页为选定员工，对话页为会话绑定的员工。
  // 任务会话不绑实例，但对话对象就是通用助手 —— 解析到它，否则一发送「技能 / 模型」
  // 面板就会凭空消失，那正是要避免的那类跳动。
  const composerAgentId = isDispatchChat
    ? assistantId
    : view === 'new' ? newAgent || null : activeInstanceId
  const agentSkills = useAgentEnabledSkills(composerAgentId)
  // 换模型要引擎支持按轮次切换，目前只有 dataagent 有这条通路。
  const modelSwitchable = useModelSwitchable(composerAgentId)
  const effort = useWorkbenchStore(effectiveEffort)

  // 引擎自报的命令。拿到了就以它为准 —— 平台不该自己编一份跟引擎撞名。
  const engineCommands = useAgentCommands(composerAgentId, currentSessionId)

  // 输入框 `/` 面板的候选。引擎认斜杠且真报出了命令才列它的（判断见
  // shouldUseEngineCommands），否则退回平台兜底（动作命令 + 技能展开），后者按可用性
  // 过滤而不是置灰：面板只有几行高，摆一堆点不动的条目只会让人多翻两下。
  const useEngineCommands = shouldUseEngineCommands(engineCommands)
  const slashCommands = useMemo(
    () => useEngineCommands
      ? buildEngineSlashCommands(engineCommands.commands)
      : buildSlashCommands({
        skills: agentSkills,
        canStop: streamingForCurrent || dispatchPending,
        canSwitchModel: modelSwitchable,
        isNewView: view === 'new',
      }),
    [useEngineCommands, engineCommands, agentSkills, streamingForCurrent, dispatchPending, modelSwitchable, view],
  )

  // Composer 自己消费的动作（打开它内部的技能 / 模型 / 权限面板）不会走到这里。
  const onSlashAction = (id: string) => {
    const wb = useWorkbenchStore.getState()
    if (id === 'stop') {
      void wb.abortCurrentRun()
      return
    }
    if (id === 'new') {
      // 与 nav('new') 同一套 —— 不清掉当前会话，下一次发送会被 startDispatch 的
      // reuseId 归进上一条会话，用户看到的是「追加到历史」。区别是留在当前这位员工
      // 身上：命令是在他的对话里打的。
      if (composerAgentId) {
        setNewAgent(composerAgentId)
        setAgentPicked(true)
      }
      wb.startNewConversation(composerAgentId)
      setView('new')
    }
  }

  const composerEl = (large: boolean) => (
    <Composer
      large={large}
      value={draft}
      onChange={setDraft}
      onSend={onSend}
      placeholder={
        isAssistantTarget
          ? '描述你要解决的问题，简单的助手自己办，需要专业能力时把人拉齐…'
          : large
            ? '给智能体下达任务，或描述你的问题…'
            : '回复智能体…（Shift+Enter 换行）'
      }
      models={models}
      // 技能面板只展示当前上下文智能体「已安装且已启用」的技能，与其编辑页「技能」标签同源。
      pluginCatalog={agentSkills}
      model={model}
      modelReadOnly={!modelSwitchable}
      setModel={(id) => void useWorkbenchStore.getState().applyModel(id)}
      effort={effort ?? ''}
      // 强度与模型同一条通路（set_runtime_config），支持换模型的引擎才支持它。
      setEffort={
        modelSwitchable
          ? (v) => void useWorkbenchStore.getState().applyEffort(v)
          : undefined
      }
      plugins={agentSkills.map((p) => p.id)}
      setPlugins={() => {}}
      perm={perm}
      setPerm={setPerm}
      attachments={pendingFiles.map((f) => ({ id: f.id, name: f.name, size: '' }))}
      onAttach={(files) => files.forEach((f) => void useWorkbenchStore.getState().uploadAndAttach(f))}
      onRemoveAttach={(id) => useWorkbenchStore.getState().removePendingFile(id)}
      sending={streamingForCurrent || dispatchPending}
      onStop={() => void useWorkbenchStore.getState().abortCurrentRun()}
      onManageSkills={composerAgentId ? () => openAgentSkills(composerAgentId) : undefined}
      // 任务会话不绑实例，没有「这位员工连没连上」可看。
      blocked={isDispatchChat ? false : composerBlocked}
      blockedBusy={blockedBusy}
      blockedHint={blockedHint}
      blockedPlaceholder={blockedBusy ? 'AI 员工学习中…' : 'AI 员工未连接…'}
      slashCommands={slashCommands}
      onSlashAction={onSlashAction}
    />
  )

  const onNav = (id: View) => {
    if (
      id === 'new' || id === 'agents' || id === 'market' ||
      id === 'knowledge' || id === 'skills' || id === 'channels' ||
      id === 'schedules' || id === 'admin'
    ) {
      setEditingId(null)
      setEditInitialTab(undefined)
      // 「新任务」必须离开当前会话：不清掉 currentSessionId 的话，下一次发送会被
      // startDispatch 的 reuseId 归进上一条任务会话，用户看到的是「追加到历史」。
      // 同时把对话对象放回通用助手：newTaskForAgent / 分派转交会把 newAgent 钉在某位
      // 员工身上，不重置的话这里点出来的是他的单聊，而不是走调度链路的新任务。
      // assistantId 尚未就绪（实例列表还在拉）时清成「未选」，交给下面的默认助手
      // effect 在 agents 到位后补上。
      if (id === 'new') {
        setNewAgent(assistantId ?? '')
        setAgentPicked(assistantId != null)
        useWorkbenchStore.getState().startNewConversation(assistantId)
      }
      setView(id)
    }
  }
  const openConvo = (cid: string) => {
    void useWorkbenchStore.getState().switchSession(cid)
    setView('chat')
  }
  // 从「任务」列表的智能体分组直接为该智能体发起新任务：进入新任务页并预选它
  const newTaskForAgent = (agentId: string) => {
    setEditingId(null)
    setEditInitialTab(undefined)
    setNewAgent(agentId)
    setAgentPicked(true)
    setView('new')
  }
  const openConvoFor = (agentId: string) => {
    // 通用助手不开单聊：它的会话必须是不绑实例的任务会话（走调度链路），
    // 从这里直接 startNewConversation 会又落一条普通单聊，分诊/建群全都不会发生。
    if (isDispatcherId(agentId, agents)) {
      newTaskForAgent(agentId)
      return
    }
    // 始终创建新对话，不跳转到已有的历史会话。
    const wb = useWorkbenchStore.getState()
    wb.startNewConversation(agentId)
    setView('chat')
  }
  const openTeam = (tid: string) => {
    setActiveTeam(tid)
    setView('team')
  }
  // 建群成功卡的「跳转到群聊」。群刚建出来，左栏那份团队列表还是建群之前拉的，
  // 直接 openTeam 会因为 `teams.find(...) || teams[0]` 落到别的群上 —— 先补齐列表。
  const openDispatchGroup = async (wsId: string) => {
    const ts = useTeamsStore.getState()
    if (!ts.teams.some((t) => t.id === wsId)) await ts.fetchTeams()
    openTeam(wsId)
  }

  // §7-3 修订：群建好后自动跳转到群聊视图，并删除单聊会话。
  // dispatchGroup.workspaceId 从 null 变为有值时触发（workspace_ready 事件设置的）。
  useEffect(() => {
    if (!dispatchGroup?.workspaceId) return
    const { workspaceId, sessionId } = dispatchGroup
    // 切到群聊视图
    void openDispatchGroup(workspaceId)
    // 异步删除单聊会话（不阻塞跳转），并清空 dispatchGroup 防止重复触发
    void (async () => {
      const wb = useWorkbenchStore.getState()
      await wb.deleteSession(sessionId)
      // 清掉 dispatchGroup，不再在已删除的会话上渲染卡
      useWorkbenchStore.setState({ dispatchGroup: null, dispatchWorkspaceId: null })
    })()
  }, [dispatchGroup?.workspaceId])
  const handleExport = async (instanceId: string) => {
    try {
      const { blob, filename } = await downloadFile(`/instances/${instanceId}/export`)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = filename
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
    } catch {
      // 导出失败（如实例未运行）：可接入全局 toast；此处静默，后续按需补提示。
    }
  }

  // 调度过程卡：等用户过方案 / 已定人正在做 / 已失败可点选（互斥，由 store 保证）。
  // 只在承载它的会话里显示 —— 用户可能已经切到另一条任务会话去了。
  // 「群已建好」不再摆卡（§7-3 修订：直接跳转群聊），dispatchGroup 仅用于 useEffect 触发跳转。
  const gate = dispatchGate?.sessionId === currentSessionId ? dispatchGate : null
  const assignment =
    dispatchAssignment?.sessionId === currentSessionId ? dispatchAssignment : null
  const fallback = dispatchFallback?.sessionId === currentSessionId ? dispatchFallback : null
  const dispatchNotice = gate ? (
    <DispatchGateCard
      gate={gate}
      agents={agents}
      onConfirm={(ids, note) =>
        void useWorkbenchStore.getState().confirmDispatch(ids, note)
      }
      onReject={() => void useWorkbenchStore.getState().rejectDispatchGate()}
      onCreateAgent={() => setView('agents')}
    />
  ) : fallback ? (
    <DispatchFallbackCard
      fallback={fallback}
      agents={agents}
      onPick={(instanceId) => handOffToAgent(instanceId, fallback.objective)}
      onRetry={() => {
        const objective = fallback.objective
        const wb = useWorkbenchStore.getState()
        wb.clearDispatchFallback()
        void wb.startDispatch(objective)
      }}
      onDismiss={() => useWorkbenchStore.getState().clearDispatchFallback()}
      onCreateAgent={() => setView('agents')}
    />
  ) : assignment ? (
    <DispatchAssignmentCard
      assignment={assignment}
      onReassign={() => void useWorkbenchStore.getState().reassignDispatch()}
    />
  ) : null

  const chatAgent = useAgentById(activeInstanceId)
  // 打开着会话（或待发起会话）时，对话页永远要渲染出来。绑定员工在实例列表里查
  // 不到不是「没有对话」—— 退回空状态会把输入框一并抽走，用户既发不出下一句，也
  // 看不到这一轮的报错。这时用会话自带的身份快照顶上。
  const chatOpen = currentSessionId != null || pendingInstanceId != null
  const chatAgentOrFallback = chatAgent ?? (chatOpen ? sessionToFallbackAgent(currentSession) : null)
  const chatTitle = currentSessionId
    ? sessions.find((s) => s.id === currentSessionId)?.title || '新任务'
    : '新任务'
  const teams = useTeams()
  // 指名要打开哪个群时就**只认它**：刚由通用助手建出来的群还没进这份列表，回落
  // `teams[0]` 会把用户送进另一个群 —— 界面上看着像「跳转没生效」。没指名（首次
  // 进群组页）才回落到第一个。
  const team = activeTeam
    ? teams.find((x) => x.id === activeTeam)
    : teams[0]
  // 群聊页真正要打开的那个群。列表里查不到不代表它不存在（临时群、列表尚未刷新），
  // GroupChatView 拿到 workspaceId 会自己按 id 把名称与成员拉齐。
  const openWorkspaceId = activeTeam ?? team?.id ?? null
  // 列表里没有时给一份占位。必须 memo：GroupChatView 把 team 放在拉成员的依赖里，
  // 每帧新对象会让它一直重拉。
const groupTeam = useMemo(
() => team ?? (openWorkspaceId ? {
id: openWorkspaceId, name: '', desc: '', role: '',
members: [], memberCount: 0, coordinatorId: null, lastMessageAt: null,
} : null),
[team, openWorkspaceId],
)

  const rootStyle = {
    '--accent': ACCENT,
    '--rail': RAIL_TINT ? '#fbfbfa' : '#ffffff',
    fontSize: 15 * FONT_SCALE,
    display: 'flex',
  } as CSSProperties

  // 首屏 / 开通 / 错误态
  let body: ReactNode = null
  if (status === 'unprovisioned' || provisioning) {
    body = (
      <div style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 16, textAlign: 'center' }}>
        <div style={{ fontSize: 18, fontWeight: 600, color: 'var(--ink-900)' }}>开通智能工作台</div>
        <div style={{ maxWidth: 360, fontSize: 14, color: 'var(--ink-500)' }}>首次使用需要为你初始化工作台环境。</div>
        <Btn variant="primary" onClick={() => void useWorkbenchStore.getState().provision()}>
          {provisioning ? '正在开通…' : '开通工作台'}
        </Btn>
      </div>
    )
  } else if (status === 'error') {
    body = <Centered>加载失败，请稍后重试。</Centered>
  } else if (!booted) {
    body = <Centered>正在加载工作台…</Centered>
  }

  if (body) {
    return (
      <div className="agentos-root" style={rootStyle}>
        {body}
      </div>
    )
  }

  return (
    <div className="agentos-root" style={rootStyle}>
      {view === 'admin' ? (
        <AdminApp
          tab={adminTab}
          onTabChange={setAdminTab}
          onBackToWorkbench={() => setView('new')}
          onLogout={() => useAuthStore.getState().logout().then(() => { window.location.href = '/login' })}
          onOpenChat={openConvoFor}
        />
      ) : (
        <>
          <Rail
            view={view}
            activeConvo={currentSessionId ?? ''}
            activeTeam={activeTeam}
            onNav={onNav}
            onOpenConvo={openConvo}
            onOpenTeam={openTeam}
            onCreateTeam={() => setMemberModal({ open: true, base: null })}
            onNewTaskForAgent={newTaskForAgent}
            onManageAgent={(id) => {
              setEditInitialTab(undefined)
              setEditingId(id)
              setView('agents')
            }}
            isAdmin={useAuthStore.getState().user?.is_super_admin || useAuthStore.getState().user?.portal_org_role === 'admin'}
            onLogout={() => useAuthStore.getState().logout().then(() => { window.location.href = '/login' })}
          />

          <main style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', background: 'var(--canvas)' }}>
            {view === 'new' && (
              <NewMessageView
                agents={agents}
                agentId={newAgent}
                setAgentId={(id) => { setNewAgent(id); setAgentPicked(true) }}
                composer={composerEl(true)}
                onQuickPrompt={(prompt) => setDraft(prompt)}
              />
            )}
            {view === 'chat' &&
              // 建好群不再把视图硬切成群聊：单聊里留一张建群成功卡（dispatchNotice），
              // 用户点「跳转到群聊」才过去。群本身已经转正、在群组列表里，走常规
              // 团队视图即可。两处都保留是已决策 §7-3 的形态。
              (isDispatchChat ? (
                <ChatView
                  agent={resolveDispatcher(agents)}
                  title={chatTitle}
                  items={chatItems}
                  layout={CHAT_LAYOUT}
                  composer={composerEl(false)}
                  tasks={side.tasks}
                  artifacts={side.artifacts}
                  files={side.files}
                  notice={dispatchNotice}
                />
              ) : chatAgentOrFallback ? (
                <ChatView
                  agent={chatAgentOrFallback}
                  title={chatTitle}
                  items={chatItems}
                  layout={CHAT_LAYOUT}
                  composer={composerEl(false)}
                  tasks={side.tasks}
                  artifacts={side.artifacts}
                  files={side.files}
                  notice={<BackgroundTasksNotice tasks={backgroundTasks} />}
                  onAddMember={() => setMemberModal({ open: true, base: activeInstanceId })}
                />
              ) : (
                <Centered>请选择一个任务，或在「智能体」中开启对话。</Centered>
              ))}
            {view === 'agents' &&
              (editingId ? (
                <AgentEditPanel
                  agentId={editingId}
                  initialTab={editInitialTab}
                  onBack={() => {
                    setEditingId(null)
                    setEditInitialTab(undefined)
                  }}
                />
              ) : (
                <AgentsView
                  onOpenChat={openConvoFor}
                  onCreateTeam={(id) => setMemberModal({ open: true, base: id })}
                  onEditAgent={(id) => { setEditInitialTab(undefined); setEditingId(id) }}
                  onNewAgent={() => setNewAgentModal(true)}
                  onImport={() => setImportModal(true)}
                  onExport={handleExport}
                  onClone={(id) => setCloneAgent(agents.find((a) => a.id === id) ?? null)}
                  onDelete={(id) => setDeleteAgent(agents.find((a) => a.id === id) ?? null)}
                />
              ))}
            {/* 'knowledge' 是旧存档和 /knowledge 深链的落点：市场页开在知识库那一栏。 */}
            {(view === 'market' || view === 'knowledge') && (
              <MarketView initialCat={view === 'knowledge' ? 'kb' : 'skill'} />
            )}
            {view === 'schedules' && <SchedulesView />}
            {view === 'skills' && <SkillsView />}
            {view === 'channels' && <ChannelsView />}
            {view === 'team' &&
              (openWorkspaceId && groupTeam ? (
                <GroupChatView
                  key={openWorkspaceId}
                  team={groupTeam}
                  workspaceId={openWorkspaceId}
                  onManage={(t) => { setManageTeam(t); setManageOpen(true) }}
                />
              ) : (
                <Centered>暂无群组。</Centered>
              ))}
          </main>
        </>
      )}

      {/* modals */}
      <AddMemberModal
        open={memberModal.open}
        baseAgent={memberModal.base}
        onClose={() => setMemberModal({ open: false, base: null })}
        onCreate={async (name, ids) => {
          const id = await useTeamsStore.getState().createTeam(name, ids)
          setActiveTeam(id)
          setView('team')
        }}
      />
      <NewAgentWizard open={newAgentModal} onClose={() => setNewAgentModal(false)} />
      <ImportAgentWizard open={importModal} onClose={() => setImportModal(false)} />
      <DeleteAgentModal agent={deleteAgent} onClose={() => setDeleteAgent(null)} />
      <CloneAgentModal agent={cloneAgent} onClose={() => setCloneAgent(null)} />
      <ManageGroupModal
        open={manageOpen}
        team={manageTeam}
        onClose={() => setManageOpen(false)}
        onSaved={() => void useTeamsStore.getState().fetchTeams()}
      />
    </div>
  )
}
