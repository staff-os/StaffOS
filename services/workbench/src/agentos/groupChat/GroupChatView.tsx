// GroupChatView.tsx — 群聊界面：消息列表 + 成员浮层 + 输入（@成员 / 默认 TL 回复）。
// 发送 POST /workspaces/{id}/chat{message,mentions}；无 @ → mentions=[TL]，@某体 → mentions=[该体]。
// 实时：订阅 /workspaces/{id}/events（SSE）。流式事件（typing/thinking/chunk/tool/citation）
// 驱动进行中气泡实时渲染（对齐工作台单聊体验）；done/error/message:new 去抖 refetch 落库消息。
import { useEffect, useMemo, useRef, useState } from 'react'
import { Icon } from '../icons'
import { Avatar, Badge, Btn, Popover, UserAvatar } from '../primitives'
import { Composer } from '../composer'
import { api } from '@/lib/api'
import { useWorkbenchStore } from '@/store/workbench'
import { fmtBytes, type TeamVm } from '../adapters'
import type { Agent } from '../data'
import type { ToolCall } from '@/store/agentRun'
import type { Artifact, Citation } from '@/lib/agent-events'
import {
  Citations,
  InlineArtifacts,
  Markdown,
  PreReplyFold,
  ProcessNote,
  ThinkingBlock,
  ThinkingDots,
  ToolCallCard,
} from '../chat'
import { subscribeWorkspaceEvents, type WorkspaceEventData } from './workspaceEvents'
import { GroupSidebar, type GroupArtifact } from './GroupSidebar'
import { DISPATCHER_AGENT } from '../dispatch/dispatcher'

/** 群聊消息附件：agent_file（沙箱产物，可下载）/ citation（引用来源）/ thinking（思考过程）/ 其余为用户上传附件。 */
interface WsAttachment {
  type?: string
  id?: string
  name?: string
  size?: number
  content_type?: string | null
  path?: string
  url?: string
  source_type?: string
  source_id?: string
  title?: string
  snippet?: string | null
  location?: string | null
  kb_id?: string | null
  /** thinking 类型附件的思考文本 */
  text?: string
  /** thinking 类型附件的耗时（毫秒） */
  elapsed_ms?: number
}

interface WsMessage {
  id: string
  sender_type: string
  sender_id: string | null
  sender_name: string
  content: string
  message_type?: string
  attachments?: WsAttachment[] | null
  created_at: string | null
}

/** 进行中回复的时间序段：思考 / 工具 / 正文，忠实还原 agent 执行顺序。 */
type StreamSeg =
  | { kind: 'thinking'; text: string }
  | { kind: 'text'; text: string }
  | { kind: 'tool'; callId: string }

interface StreamingReply {
  agentName: string
  segments: StreamSeg[]
  tools: Record<string, ToolCall>
  citations: Citation[]
  error?: string
  /** done/collaboration 后置位；refetch 拿到落库消息后统一清除，避免闪烁。 */
  done?: boolean
}

function fileAttToArtifact(a: WsAttachment): Artifact {
  return {
    id: a.path || a.name || '',
    kind: 'file' as Artifact['kind'],
    name: a.name || 'file',
    url: a.url,
    mime_type: a.content_type,
    size: a.size,
    metadata: {},
  }
}

function citeAttToCitation(a: WsAttachment, i: number): Citation {
  return {
    id: a.id || `cite-${i}`,
    source_type: (a.source_type as Citation['source_type']) || 'kb',
    source_id: a.source_id || '',
    title: a.title || '未命名文档',
    snippet: a.snippet ?? null,
    location: a.location ?? null,
    kb_id: a.kb_id ?? null,
  }
}

/** 通用助手是群聊的显式成员（虚拟实例），补进成员列表让头像、@补全、成员浮层都能渲染。 */
function withDispatcher(t: TeamVm): TeamVm {
  if (t.members.some((m) => m.id === DISPATCHER_AGENT.id)) return t
  return { ...t, members: [...t.members, DISPATCHER_AGENT] }
}

/** 交给外部（管理群组 modal）的成员列表必须剔除虚拟成员：它没有实例，
 *  会在名单里显示成一条 `__dispatcher__`，保存时还会对它发一次加成员请求。 */
function withoutDispatcher(t: TeamVm): TeamVm {
  const members = t.members.filter((m) => m.id !== DISPATCHER_AGENT.id)
  return { ...t, members, memberCount: members.length }
}

export function GroupChatView({
  team,
  onManage,
  workspaceId,
}: {
  team: TeamVm
  onManage: (team: TeamVm) => void
  workspaceId?: string
}) {
  const [messages, setMessages] = useState<WsMessage[]>([])
  const [loading, setLoading] = useState(true)
  const [input, setInput] = useState('')
  // mentions 可含成员 id 或 '__all__'（广播全员）；由输入框内 @ 补全选择填充。
  const [mentions, setMentions] = useState<Set<string>>(new Set())
  const [sending, setSending] = useState(false)
  // 「停止」请求在途，防连点（一次就够，后端是按群一把停）。
  const [stopping, setStopping] = useState(false)
  // 已上传待随下条消息发出的群组文件（对应 chat 接口的 file_ids）。
  const [pendingFiles, setPendingFiles] = useState<{ id: string; name: string; size: string }[]>([])
  const [showMembers, setShowMembers] = useState(false)
  // 进行中回复：instance_id -> 流式状态（SSE 事件驱动）。
  const [streaming, setStreaming] = useState<Record<string, StreamingReply>>({})
  // @ 自动补全浮层
  const [atOpen, setAtOpen] = useState(false)
  const [atQuery, setAtQuery] = useState('')
  const [atHi, setAtHi] = useState(0)
  // 侧边栏（任务/产物/文件）：抽屉式，与单聊的 drawer 布局一致。
  const [sideOpen, setSideOpen] = useState(false)
  // 黑板任务 / 共享文件的 SSE 事件不改消息列表，只递增对应的 key 让侧边栏重拉。
  const [taskReloadKey, setTaskReloadKey] = useState(0)
  const [fileReloadKey, setFileReloadKey] = useState(0)
  const memberBtnRef = useRef<HTMLButtonElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const taRef = useRef<HTMLTextAreaElement>(null)
  const reloadTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  // 已知成员 id / 已为哪些陌生 id 请求过重拉。SSE 回调是闭包，读 state 会拿到
  // 注册那一刻的旧值，这两个必须走 ref。
  const memberIdsRef = useRef<Set<string>>(new Set())
  const pendingMemberFetch = useRef<Set<string>>(new Set())

  // 当从通用助手进入时，workspaceId 指向一个不在 teams 列表中的临时群聊，
  // 成员要按 workspaceId 现拉。
  const [resolvedTeam, setResolvedTeam] = useState<TeamVm>(() => withDispatcher(team))
  // 成员是否已对齐当前 workspaceId。拉取期间沿用上一个群的名单，点「管理群组」
  // 就会弹出上一个群 —— 未就绪时禁用入口，宁可让用户多等一下。
  const [teamReady, setTeamReady] = useState(!workspaceId)
  // 成员重拉计数。通用助手是边干活边把人请进群的（按需邀请），成员列表不能只在
  // 切群时拉一次，否则后进来的员工没有头像、@ 补全里也找不到他。
  const [memberReloadKey, setMemberReloadKey] = useState(0)

  // 切群先清空成员：残留的旧成员会串台到头像、@补全和管理弹窗。这一步与下面的
  // 拉取分开，免得每次「有新成员」的重拉都把列表清空一次造成闪烁。
  useEffect(() => {
    if (!workspaceId) {
      setResolvedTeam(withDispatcher(team))
      setTeamReady(true)
      return
    }
    const placeholder: TeamVm =
      team.id === workspaceId
        ? { ...team, members: [], memberCount: 0 }
        : { id: workspaceId, name: '', desc: '', role: '', members: [], memberCount: 0, coordinatorId: null, lastMessageAt: null }
    setResolvedTeam(withDispatcher(placeholder))
    setTeamReady(false)
  }, [workspaceId, team])

  useEffect(() => {
    if (!workspaceId) return
    let cancelled = false
    ;(async () => {
      try {
        const { data } = await api.get<{ id: string; name: string; description: string; agents: { instance_id: string; name: string }[]; coordinator_instance_id?: string }>(`/workspaces/${workspaceId}`)
        if (cancelled) return
        const members: Agent[] = (data.agents || []).map((b) => ({ id: b.instance_id, name: b.name, tagline: '', icon: 'Agent' as const, bg: '#a78bfa', fg: '#fff', desc: '', builtin: [], tasks: [] }))
        // 通用助手作为群聊显式成员（虚拟），让消息气泡头像、成员侧栏、@补全都能正确渲染。
        members.push(DISPATCHER_AGENT)
        // memberCount 与侧边栏「群组」列表同口径 —— 只数真实 AI 员工，所以要把刚
        // push 进去的虚拟成员减掉。群内展示的人数另走 memberShownCount。
        setResolvedTeam({ id: data.id, name: data.name, desc: data.description, role: '', members, memberCount: members.length - 1, coordinatorId: data.coordinator_instance_id ?? null, lastMessageAt: null })
        setTeamReady(true)
        pendingMemberFetch.current.clear()
      } catch {
        // 拉取失败不回落到 team prop：宁可显示空成员，也不能把别的群的名单当成本群。
      }
    })()
    return () => { cancelled = true }
  }, [workspaceId, team, memberReloadKey])

  const wsId = resolvedTeam.id

  const memberById = useMemo(() => new Map(resolvedTeam.members.map((m) => [m.id, m])), [resolvedTeam.members])
  useEffect(() => { memberIdsRef.current = new Set(memberById.keys()) }, [memberById])

  // 头像旁的「N 人」与成员浮层里的条数必须是同一个数。`memberCount` 是后端的
  // AI 员工数（不含通用助手这个虚拟成员），拿它当浮层的标题数就会比列出来的少一个。
  const memberShownCount = resolvedTeam.members.length

  const load = async () => {
    try {
      const { data } = await api.get<WsMessage[]>(`/workspaces/${wsId}/messages?limit=100`)
      const list = (data || []).slice().sort((a, b) => (a.created_at || '').localeCompare(b.created_at || ''))
      setMessages(list)
      // 落库消息已就位，清掉已完成的进行中气泡（内容由落库消息接替展示）。
      setStreaming((prev) => {
        const next: Record<string, StreamingReply> = {}
        for (const [iid, r] of Object.entries(prev)) if (!r.done) next[iid] = r
        return next
      })
    } catch {
      /* keep prior */
    } finally {
      setLoading(false)
    }
  }
  const scheduleReload = () => {
    if (reloadTimer.current) clearTimeout(reloadTimer.current)
    reloadTimer.current = setTimeout(() => void load(), 600)
  }

  // 更新某个 agent 的进行中状态（不存在则新建）。
  const upsertStreaming = (iid: string, agentName: string, fn: (r: StreamingReply) => StreamingReply) => {
    // 说话的人不在成员列表里 —— 他是刚被通用助手请进来的，重拉一次成员，
    // 否则头像、@ 补全里一直没有他。同一个 id 只请求一次，免得每个 token 都触发。
    if (iid && !memberIdsRef.current.has(iid) && !pendingMemberFetch.current.has(iid)) {
      pendingMemberFetch.current.add(iid)
      setMemberReloadKey((k) => k + 1)
    }
    setStreaming((prev) => {
      const cur = prev[iid] || { agentName, segments: [], tools: {}, citations: [] }
      return { ...prev, [iid]: fn({ ...cur, agentName: agentName || cur.agentName }) }
    })
  }

  // 追加思考/正文段：只与上一段同类合并。连续的 thinking 增量因此仍然只产生一个
  // ThinkingBlock（不会每个 token 一个折叠头），而工具调用之后的新一轮思考另起一段，
  // 保持与 agent 真实执行顺序一致——回填到第一个思考段会让时间序错乱。
  const appendSeg = (r: StreamingReply, kind: 'thinking' | 'text', text: string): StreamingReply => {
    const segments = r.segments.slice()
    const last = segments[segments.length - 1]
    if (last && last.kind === kind) segments[segments.length - 1] = { kind, text: last.text + text }
    else segments.push({ kind, text })
    return { ...r, segments }
  }

  const onWsEvent = (name: string, data: WorkspaceEventData) => {
    const iid = typeof data.instance_id === 'string' ? data.instance_id : ''
    const agentName = typeof data.agent_name === 'string' ? data.agent_name : ''
    switch (name) {
      case 'agent:typing':
        if (iid) upsertStreaming(iid, agentName, (r) => ({ ...r, error: undefined, done: false }))
        return
      case 'agent:thinking': {
        const t = typeof data.content === 'string' ? data.content : ''
        if (iid && t) upsertStreaming(iid, agentName, (r) => appendSeg(r, 'thinking', t))
        return
      }
      case 'agent:chunk': {
        const t = typeof data.content === 'string' ? data.content : ''
        if (iid && t) upsertStreaming(iid, agentName, (r) => appendSeg(r, 'text', t))
        return
      }
      case 'agent:tool': {
        const callId = typeof data.call_id === 'string' ? data.call_id : ''
        if (!iid || !callId) return
        let args: Record<string, unknown> = {}
        let argsRaw = ''
        if (typeof data.arguments === 'string') {
          argsRaw = data.arguments
          try {
            const parsed = JSON.parse(data.arguments)
            if (parsed && typeof parsed === 'object') args = parsed as Record<string, unknown>
          } catch {
            /* 参数留 raw 展示 */
          }
        }
        upsertStreaming(iid, agentName, (r) => ({
          ...r,
          segments: [...r.segments, { kind: 'tool', callId }],
          tools: {
            ...r.tools,
            [callId]: {
              call_id: callId,
              name: typeof data.name === 'string' ? data.name : 'tool',
              source: 'builtin',
              args,
              args_raw: argsRaw,
              status: 'running',
              started_at: new Date().toISOString(),
            } as ToolCall,
          },
        }))
        return
      }
      case 'agent:tool_result': {
        const callId = typeof data.call_id === 'string' ? data.call_id : ''
        if (!iid || !callId) return
        upsertStreaming(iid, agentName, (r) => {
          const tc = r.tools[callId]
          if (!tc) return r
          const ok = data.ok !== false
          return {
            ...r,
            tools: {
              ...r.tools,
              [callId]: {
                ...tc,
                status: ok ? 'done' : 'failed',
                result: data.result,
                error: typeof data.error === 'string' ? data.error : null,
                latency_ms: typeof data.latency_ms === 'number' ? data.latency_ms : undefined,
                finished_at: new Date().toISOString(),
              },
            },
          }
        })
        return
      }
      case 'agent:citation': {
        const cite = data.citation
        if (iid && cite && typeof cite === 'object') {
          upsertStreaming(iid, agentName, (r) => ({ ...r, citations: [...r.citations, cite as Citation] }))
        }
        return
      }
      case 'agent:done':
      case 'agent:collaboration':
        if (iid) upsertStreaming(iid, agentName, (r) => ({ ...r, done: true }))
        scheduleReload()
        return
      case 'agent:error': {
        const detail = (typeof data.error_detail === 'string' && data.error_detail)
          || (typeof data.error === 'string' && data.error) || '回复失败'
        if (iid) upsertStreaming(iid, agentName, (r) => ({ ...r, error: detail }))
        scheduleReload()
        return
      }
      // 有人加入办公室（通用助手按需邀请，或用户在管理群组里加人）：成员列表要跟上。
      case 'system:welcome':
        setMemberReloadKey((k) => k + 1)
        scheduleReload()
        return
      // 黑板任务 / 共享文件变更只影响侧边栏，落到 default 会白白重拉消息列表。
      case 'task:created':
      case 'task:updated':
      case 'task:status_changed':
        setTaskReloadKey((k) => k + 1)
        return
      case 'file:created':
      case 'file:uploaded':
      case 'file:deleted':
        setFileReloadKey((k) => k + 1)
        return
      default:
        scheduleReload()
    }
  }

  // 切换群聊 → 重新加载 + 订阅 SSE。
  useEffect(() => {
    setLoading(true)
    setMessages([])
    setMentions(new Set())
    setStreaming({})
    setTaskReloadKey(0)
    setFileReloadKey(0)
    void load()
    const ctrl = new AbortController()
    void subscribeWorkspaceEvents(wsId, onWsEvent, ctrl.signal)
    return () => {
      ctrl.abort()
      if (reloadTimer.current) clearTimeout(reloadTimer.current)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wsId])

  // 新消息 / 流式内容变化 → 滚到底。
  // 用 rAF 延迟一帧，等 Markdown / 附件等异步内容渲染完再读 scrollHeight，
  // 否则初始加载时高度还没撑开，滚动位置会停在中间（用户看到"前面还有几条"）。
  useEffect(() => {
    const id = requestAnimationFrame(() => {
      scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: 'auto' })
    })
    return () => cancelAnimationFrame(id)
  }, [messages.length, streaming])

  // 侧边栏「产物」：从已落库的消息附件里聚合 agent 生成的文件，按 path 去重，新的在前。
  const artifacts = useMemo(() => {
    const seen = new Set<string>()
    const list: GroupArtifact[] = []
    for (let i = messages.length - 1; i >= 0; i--) {
      for (const a of messages[i].attachments || []) {
        if (a.type !== 'agent_file' || !a.url) continue
        const key = a.path || a.url
        if (seen.has(key)) continue
        seen.add(key)
        list.push({
          id: key,
          name: a.name || 'file',
          size: a.size,
          contentType: a.content_type,
          url: a.url,
        })
      }
    }
    return list
  }, [messages])

  // 候选列表：「所有人」（__all__）+ 按 query 过滤的成员。
  const atItems = useMemo(() => {
    const q = atQuery.trim().toLowerCase()
    const items: { id: string; name: string; sub?: string; agent?: TeamVm['members'][number] }[] = []
    if (!q || '所有人'.includes(q)) items.push({ id: '__all__', name: '所有人', sub: '广播给所有 AI 员工' })
    for (const m of resolvedTeam.members) {
      if (!q || m.name.toLowerCase().includes(q)) items.push({ id: m.id, name: m.name, agent: m })
    }
    return items
  }, [atQuery, resolvedTeam.members])

  // 输入时检测光标前的 @<query> token（@ 后到空白前），命中则开补全浮层。
  const detectAt = (value: string, caret: number) => {
    const upto = value.slice(0, caret)
    const at = upto.lastIndexOf('@')
    if (at === -1) { setAtOpen(false); return }
    const between = upto.slice(at + 1)
    if (/\s/.test(between)) { setAtOpen(false); return }
    setAtQuery(between)
    setAtHi(0)
    setAtOpen(true)
  }

  const onInput = (value: string) => {
    setInput(value)
    // Composer 只回传值，光标位置从 textarea 本体读 —— @ token 要按光标前的文本定位。
    detectAt(value, taRef.current?.selectionStart ?? value.length)
  }

  // 选中候选：把文本里的 @<query> 替换为 @<Name> ，并登记 mention。
  const pickAt = (item: { id: string; name: string }) => {
    const ta = taRef.current
    const caret = ta?.selectionStart ?? input.length
    const at = input.slice(0, caret).lastIndexOf('@')
    if (at === -1) { setAtOpen(false); return }
    const before = input.slice(0, at)
    const after = input.slice(caret)
    const insert = `@${item.name} `
    const next = before + insert + after
    setInput(next)
    setMentions((prev) => {
      const n = new Set(prev)
      if (item.id === '__all__') { n.clear(); n.add('__all__') }
      else { n.delete('__all__'); n.add(item.id) }
      return n
    })
    setAtOpen(false)
    requestAnimationFrame(() => {
      const pos = (before + insert).length
      ta?.focus()
      ta?.setSelectionRange(pos, pos)
    })
  }

  /** 上传到群组文件区，拿到的 id 随下条消息一起发出（后端 chat 接口的 file_ids）。 */
  const attachFiles = async (files: File[]) => {
    for (const f of files) {
      const form = new FormData()
      form.append('file', f)
      try {
        const { data } = await api.upload<{ id: string; name: string; size: number }>(
          `/workspaces/${wsId}/files/upload`, form,
        )
        setPendingFiles((prev) => [...prev, { id: data.id, name: data.name, size: fmtBytes(data.size) }])
        setFileReloadKey((k) => k + 1)
      } catch {
        // 上传失败不进待发列表，用户会看到附件没出现 —— 比发出去一条引用不到的附件好。
      }
    }
  }

  const send = async () => {
    const text = input.trim()
    if (!text || sending) return
    // 依据文本中实际保留的 @ 词条收敛 mentions（用户手删 @Name 后不再误发）。
    const active = new Set<string>()
    if (mentions.has('__all__') && input.includes('@所有人')) active.add('__all__')
    for (const m of resolvedTeam.members) {
      if (mentions.has(m.id) && input.includes(`@${m.name}`)) active.add(m.id)
    }
    // @所有人 → 广播全员；@ 某些成员 → 发给他们；无 @ → 回退 TL（缺省首个成员）。
    // 通用助手是虚拟成员，不能作为消息投递目标，从 targets 中过滤掉。
    const targets = active.has('__all__')
      ? ['__all__']
      : active.size > 0
        ? [...active].filter((id) => id !== DISPATCHER_AGENT.id)
        : (resolvedTeam.coordinatorId && resolvedTeam.coordinatorId !== DISPATCHER_AGENT.id ? [resolvedTeam.coordinatorId] : (resolvedTeam.members.find((m) => m.id !== DISPATCHER_AGENT.id) ? [resolvedTeam.members.find((m) => m.id !== DISPATCHER_AGENT.id)!.id] : []))
    const fileIds = pendingFiles.map((f) => f.id)
    setSending(true)
    setInput('')
    setMentions(new Set())
    setPendingFiles([])
    // 乐观插入用户气泡。
    setMessages((m) => [...m, {
      id: `local-${Date.now()}`, sender_type: 'user', sender_id: null,
      sender_name: '我', content: text, created_at: new Date().toISOString(),
    }])
    try {
      await api.post(`/workspaces/${wsId}/chat`, {
        message: text, mentions: targets,
        ...(fileIds.length ? { file_ids: fileIds } : {}),
      })
      scheduleReload()
    } catch {
      /* 错误时仍保留乐观气泡；下次 reload 会以服务端为准 */
    } finally {
      setSending(false)
    }
  }

  const tlId = resolvedTeam.coordinatorId
  // 未 @ 任何人时由负责人回复；未设负责人则回落首位成员（跳过通用助手虚拟成员），与 send() 的目标保持一致。
  const firstRealMember = resolvedTeam.members.find((m) => m.id !== DISPATCHER_AGENT.id)
  const defaultReplyId = (tlId && tlId !== DISPATCHER_AGENT.id) ? tlId : (firstRealMember?.id || null)
  const mentionNames = [...mentions].filter((id) => id !== '__all__').map((id) => memberById.get(id)?.name || id)
  const replyHint = mentions.has('__all__')
    ? '将广播给所有成员'
    : mentionNames.length > 0
      ? `将 @ ${mentionNames.join('、')}`
      : defaultReplyId
        ? `默认由负责人（${memberById.get(defaultReplyId)?.name || 'TL'}）回复，@所有人 可让全体回复`
        : '群组暂无成员'

  const streamingEntries = Object.entries(streaming)

  // 群里还有人在跑（有条流式气泡既没收尾也没报错）—— 发送按钮据此切成停止。
  // 任务是从单聊转交过来的时候，用户在这边看不到「生成中」的进度条，这个按钮就是
  // 他能叫停的唯一入口。
  const busy = streamingEntries.some(([, r]) => !r.done && !r.error)

  /** 停掉这个群里所有在跑的员工（隧道投递 + 调度委派，后端一把停）。 */
  const stopAll = async () => {
    if (stopping) return
    setStopping(true)
    try {
      await api.post(`/workspaces/${wsId}/chat/cancel`, {})
    } catch {
      // 停不掉就让后端的收尾事件说话，这里不弹错 —— 按钮本来就要复位。
    } finally {
      setStopping(false)
    }
    // 本地立刻收尾：CHAT_CANCEL 发到实例、实例断流再广播 done 有个来回，这期间
    // 按钮还停在「停止」上会让人以为没点动，于是又点一次。
    setStreaming((prev) => {
      const next: Record<string, StreamingReply> = {}
      for (const [iid, r] of Object.entries(prev)) next[iid] = r.done ? r : { ...r, done: true }
      return next
    })
    scheduleReload()
  }

  return (
    <div style={{ flex: 1, minWidth: 0, height: '100%', display: 'flex', flexDirection: 'column', background: 'var(--canvas)', position: 'relative' }}>
      {/* header */}
      <div style={{ flex: 'none', display: 'flex', alignItems: 'center', gap: 10, padding: '14px 22px', borderBottom: '1px solid var(--line)' }}>
        <span style={{ fontSize: 15, fontWeight: 700, color: 'var(--ink-900)' }}>{resolvedTeam.name}</span>
        <div style={{ flex: 1 }} />
        <button
          ref={memberBtnRef}
          onClick={() => setShowMembers((o) => !o)}
          style={{ display: 'inline-flex', alignItems: 'center', gap: 8, padding: '5px 10px', borderRadius: 9, border: '1px solid var(--line-2)', background: '#fff', cursor: 'pointer' }}
        >
          <span style={{ display: 'inline-flex' }}>
            {resolvedTeam.members.slice(0, 3).map((m, i) => (
              <span key={m.id} style={{ marginLeft: i === 0 ? 0 : -8 }}><Avatar agent={m} size={22} radius={7} /></span>
            ))}
          </span>
          <span style={{ fontSize: 12.5, color: 'var(--ink-600)' }}>{memberShownCount} 人</span>
        </button>
        <Btn
          variant="ghost"
          size="sm"
          onClick={() => onManage(withoutDispatcher(resolvedTeam))}
          disabled={!teamReady}
          title={teamReady ? '管理群组成员与负责人' : '成员加载中…'}
        >
          <Icon.Sliders size={15} /> 管理群组
        </Btn>
        <button
          onClick={() => setSideOpen((o) => !o)}
          title="侧边栏"
          style={{
            width: 34,
            height: 34,
            borderRadius: 9,
            border: '1px solid',
            borderColor: sideOpen ? 'var(--ink-300)' : 'var(--line-2)',
            background: sideOpen ? 'var(--hover)' : 'transparent',
            color: 'var(--ink-600)',
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            cursor: 'pointer',
            flex: 'none',
          }}
        >
          <Icon.Sidebar size={17} />
        </button>
      </div>

      <Popover open={showMembers} onClose={() => setShowMembers(false)} anchorRef={memberBtnRef} align="right" width={300} offset={8}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, padding: '4px 8px 8px', fontSize: 12.5, fontWeight: 600, color: 'var(--ink-600)' }}>
          <Icon.Team size={15} />
          团队成员
          <span style={{ flex: 1 }} />
          <span className="mono" style={{ color: 'var(--ink-400)' }}>{memberShownCount}</span>
        </div>
        <div style={{ maxHeight: 300, overflowY: 'auto' }}>
          {resolvedTeam.members.map((m) => (
            <div key={m.id} style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '8px 9px', borderRadius: 8 }}>
              <Avatar agent={m} size={34} radius={10} />
              <span style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>{m.name}</div>
                <div style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>{m.id === DISPATCHER_AGENT.id ? '协调者' : (m.id === tlId ? '团队负责人' : '成员')}</div>
              </span>
              {m.id === tlId && <Badge tone="ok">TL</Badge>}
            </div>
          ))}
        </div>
        <button
          onClick={() => { setShowMembers(false); onManage(withoutDispatcher(resolvedTeam)) }}
          disabled={!teamReady}
          style={{ width: '100%', marginTop: 6, padding: '9px 0', border: '1px dashed var(--line-2)', borderRadius: 9, background: 'transparent', color: 'var(--ink-600)', cursor: teamReady ? 'pointer' : 'not-allowed', opacity: teamReady ? 1 : 0.5, fontSize: 13, display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: 6 }}
        >
          <Icon.UserPlus size={15} /> 邀请成员
        </button>
        <div style={{ marginTop: 6 }}>
          <Btn
            variant="subtle"
            size="sm"
            onClick={() => { setShowMembers(false); onManage(withoutDispatcher(resolvedTeam)) }}
            disabled={!teamReady}
            style={{ width: '100%', justifyContent: 'center' }}
          >
            <Icon.Sliders size={15} /> 管理群组
          </Btn>
        </div>
      </Popover>

      {/* messages */}
      <div ref={scrollRef} style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '20px 0' }}>
        <div style={{ maxWidth: 760, margin: '0 auto', padding: '0 24px', display: 'flex', flexDirection: 'column', gap: 16 }}>
          {loading ? (
            <Hint text="加载中…" />
          ) : messages.length === 0 && streamingEntries.length === 0 ? (
            <Hint text="还没有消息，发条消息开始群组吧。" />
          ) : (
            <>
              {messages.map((m) => <MessageRow key={m.id} m={m} agent={m.sender_id ? memberById.get(m.sender_id) : undefined} />)}
              {streamingEntries.map(([iid, r]) => (
                <StreamingRow key={`stream-${iid}`} r={r} agent={memberById.get(iid)} />
              ))}
            </>
          )}
        </div>
      </div>

      {/* composer —— 与单聊共用同一个控件，模型/技能/权限是按员工的设置，群里关掉 */}
      <div style={{ flex: 'none', borderTop: '1px solid var(--line)', padding: '12px 24px 16px' }}>
        <div style={{ maxWidth: 760, margin: '0 auto' }}>
          <Composer
            value={input}
            onChange={onInput}
            onSend={() => void send()}
            sending={sending || busy}
            onStop={() => void stopAll()}
            placeholder="在群组里说点什么…（输入 @ 提及成员，Enter 发送，Shift+Enter 换行）"
            hint={busy ? '群里有人正在处理，点停止可以叫停' : replyHint}
            textareaRef={taRef}
            onBlur={() => setTimeout(() => setAtOpen(false), 120)}
            onKeyDown={(e) => {
              if (!atOpen || atItems.length === 0) return false
              if (e.key === 'ArrowDown') { e.preventDefault(); setAtHi((h) => (h + 1) % atItems.length); return true }
              if (e.key === 'ArrowUp') { e.preventDefault(); setAtHi((h) => (h - 1 + atItems.length) % atItems.length); return true }
              if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); pickAt(atItems[atHi]); return true }
              if (e.key === 'Escape') { e.preventDefault(); setAtOpen(false); return true }
              return false
            }}
            overlay={atOpen && atItems.length > 0 ? (
              <div style={{ position: 'absolute', left: 0, right: 0, bottom: 'calc(100% + 6px)', background: '#fff', border: '1px solid var(--line-2)', borderRadius: 12, boxShadow: 'var(--shadow-md)', padding: 6, maxHeight: 264, overflowY: 'auto', zIndex: 20 }}>
                <div style={{ padding: '4px 8px', fontSize: 11, color: 'var(--ink-400)' }}>提及</div>
                {atItems.map((it, i) => (
                  <div
                    key={it.id}
                    onMouseEnter={() => setAtHi(i)}
                    onMouseDown={(e) => { e.preventDefault(); pickAt(it) }}
                    style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '8px 9px', borderRadius: 9, cursor: 'pointer', background: i === atHi ? 'var(--active)' : 'transparent' }}
                  >
                    {it.id === '__all__' ? (
                      <span style={{ width: 30, height: 30, borderRadius: 9, background: 'var(--hover)', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none' }}>
                        <Icon.Team size={16} style={{ color: 'var(--ink-500)' }} />
                      </span>
                    ) : it.agent ? (
                      <Avatar agent={it.agent} size={30} radius={9} />
                    ) : null}
                    <span style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>{it.name}</div>
                      {it.sub && <div style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>{it.sub}</div>}
                    </span>
                    {it.id === tlId && <Badge tone="ok">TL</Badge>}
                  </div>
                ))}
              </div>
            ) : null}
            attachments={pendingFiles}
            onAttach={(files) => void attachFiles(files)}
            onRemoveAttach={(id) => setPendingFiles((prev) => prev.filter((f) => f.id !== id))}
            showModel={false}
            showSkills={false}
            showPerm={false}
            // 以下是被关掉的面板的必填项，群聊里都用不上。
            models={[]}
            pluginCatalog={[]}
            model=""
            setModel={() => {}}
            plugins={[]}
            setPlugins={() => {}}
            perm="smart"
            setPerm={() => {}}
          />
        </div>
      </div>

      {/* 侧边栏抽屉：任务 / 产物 / 文件 */}
      {sideOpen && (
        <>
          <div
            className="ncb-fade"
            onClick={() => setSideOpen(false)}
            style={{ position: 'absolute', inset: 0, background: 'rgba(17,24,39,.18)', zIndex: 40 }}
          />
          <div
            style={{
              position: 'absolute',
              top: 0,
              right: 0,
              bottom: 0,
              width: 380,
              background: '#fff',
              borderLeft: '1px solid var(--line)',
              boxShadow: 'var(--shadow-lg)',
              zIndex: 41,
              animation: 'ncb-slide-r .24s cubic-bezier(.2,.8,.2,1) both',
            }}
          >
            <GroupSidebar
workspaceId={wsId}
        members={resolvedTeam.members}
              artifacts={artifacts}
              taskReloadKey={taskReloadKey}
              fileReloadKey={fileReloadKey}
              onClose={() => setSideOpen(false)}
            />
          </div>
        </>
      )}
    </div>
  )
}

function formatMessageTime(ts?: string | null): string | undefined {
  if (!ts) return undefined
  const d = new Date(ts)
  if (isNaN(d.getTime())) return undefined
  const now = new Date()
  const sameDay = d.toDateString() === now.toDateString()
  const pad = (n: number) => n.toString().padStart(2, '0')
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`
  if (sameDay) return hm
  return `${d.getMonth() + 1}/${d.getDate()} ${hm}`
}

function AgentAvatarSlot({ agent, title }: { agent?: Agent; title?: string }) {
  if (agent) return <span title={title}><Avatar agent={agent} size={30} radius={9} /></span>
  return (
    <span title={title} style={{ width: 30, height: 30, borderRadius: 9, background: 'var(--hover)', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none' }}>
      <Icon.Agent size={17} style={{ color: 'var(--ink-500)' }} />
    </span>
  )
}

/** 进行中回复气泡：过程段（思考+工具）整体折叠为 PreReplyFold，按原始顺序渲染，正文独立。 */
function StreamingRow({ r, agent }: { r: StreamingReply; agent?: Agent }) {
  // 与单聊同一套规则：末尾连续的正文段才是答复，工具之间的叙述属于执行过程。
  const cut = (() => {
    let i = r.segments.length
    while (i > 0 && r.segments[i - 1].kind === 'text') i--
    return i
  })()
  const processSegs = r.segments.slice(0, cut)
  const textSegs = r.segments.slice(cut) as Extract<StreamSeg, { kind: 'text' }>[]

  const hasPreReply = processSegs.length > 0
  const live = !r.done && !r.error

  // 折叠态摘要
  const toolCount = Object.keys(r.tools).length
  const noteCount = processSegs.filter((s) => s.kind === 'text').length
  const summary = [
    toolCount > 0 ? `${toolCount} 次工具调用` : null,
    noteCount > 0 ? `${noteCount} 段过程说明` : null,
  ].filter((x): x is string => !!x).join(' · ') || undefined

  // 按原始顺序渲染过程段
  const lastIndex = processSegs.length - 1
  const renderProcessSeg = (seg: StreamSeg, i: number) => {
    if (seg.kind === 'thinking') {
      return <ThinkingBlock key={`think-${i}`} text={seg.text} live={live && i === lastIndex} />
    }
    if (seg.kind === 'tool') {
      const tc = r.tools[seg.callId]
      return tc ? <ToolCallCard key={`tool-${seg.callId}`} tc={tc} /> : null
    }
    if (seg.kind === 'text') return <ProcessNote key={`note-${i}`} text={seg.text} />
    return null
  }

  return (
    <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start' }}>
      <AgentAvatarSlot agent={agent} />
      <div style={{ minWidth: 0, flex: 1 }}>
        <div style={{ fontSize: 12, color: 'var(--ink-500)', marginBottom: 4 }}>{agent?.name || r.agentName}</div>
        <div style={{ display: 'block', maxWidth: '100%', background: '#fff', border: '1px solid var(--line-2)', borderRadius: '4px 14px 14px 14px', padding: '9px 13px', fontSize: 14, lineHeight: 1.6, color: 'var(--ink-900)', wordBreak: 'break-word' }}>
          {r.segments.length === 0 && !r.error && (
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, color: 'var(--ink-400)', fontSize: 12.5 }}>
              <ThinkingDots /> 正在回复…
            </span>
          )}
          {hasPreReply && (
            <PreReplyFold live={live} summary={summary}>
              {processSegs.map((seg, i) => renderProcessSeg(seg, i))}
            </PreReplyFold>
          )}
          {textSegs.map((seg, i) => (
            <Markdown key={`text-${i}`} text={seg.text} />
          ))}
          {!r.done && !r.error && r.segments.length > 0 && (
            <div style={{ marginTop: 6 }}><ThinkingDots /></div>
          )}
          {r.error && (
            <div style={{ fontSize: 13, color: 'var(--danger)' }}>回复失败：{r.error}</div>
          )}
          {r.citations.length > 0 && r.done && <Citations items={r.citations} />}
        </div>
      </div>
    </div>
  )
}

function MessageRow({ m, agent }: { m: WsMessage; agent?: Agent }) {
  // hook 必须在任何提前 return 之前无条件调用，保证每次渲染的调用顺序一致
  const user = useWorkbenchStore((s) => s.currentUser)
  if (m.sender_type === 'system') {
    return <div style={{ alignSelf: 'center', fontSize: 11.5, color: 'var(--ink-400)', background: 'var(--hover)', borderRadius: 8, padding: '4px 12px' }}>{m.content}</div>
  }
  if (m.sender_type === 'user') {
    const userName = user?.name || m.sender_name || '我'
    const tooltip = formatMessageTime(m.created_at)
    const timeStr = formatMessageTime(m.created_at)
    return (
      <div style={{ display: 'flex', justifyContent: 'flex-end', alignItems: 'flex-start', gap: 8 }}>
        <div style={{ maxWidth: '78%', display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 4 }}>
          <div style={{ background: 'var(--accent)', color: '#fff', borderRadius: '14px 14px 4px 14px', padding: '9px 13px', fontSize: 14, lineHeight: 1.6, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>{m.content}</div>
          {timeStr && <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-300)' }}>{timeStr}</span>}
        </div>
        <UserAvatar name={userName} avatarUrl={user?.avatar_url} size={30} radius={9} title={tooltip} />
      </div>
    )
  }
  // agent：思考折叠（从 attachments 恢复） + 正文 Markdown + 产物附件下载 + 引用来源。
  const atts = (m.attachments || []) as WsAttachment[]
  const files = atts.filter((a) => a.type === 'agent_file' && a.url)
  const cites = atts.filter((a) => a.type === 'citation')
  const thinkingAtt = atts.find((a) => a.type === 'thinking')
  const tooltip = formatMessageTime(m.created_at)
  const timeStr = formatMessageTime(m.created_at)
  return (
    <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start' }}>
      <AgentAvatarSlot agent={agent} title={tooltip} />
      <div style={{ minWidth: 0 }}>
        <div style={{ fontSize: 12, color: 'var(--ink-500)', marginBottom: 4 }}>{m.sender_name}</div>
        <div style={{ display: 'inline-block', maxWidth: '100%', background: '#fff', border: '1px solid var(--line-2)', borderRadius: '4px 14px 14px 14px', padding: '9px 13px', fontSize: 14, lineHeight: 1.6, color: 'var(--ink-900)', wordBreak: 'break-word' }}>
          {thinkingAtt && thinkingAtt.text && (
            <PreReplyFold
              live={false}
              elapsedMs={thinkingAtt.elapsed_ms}
              summary="思考过程"
            >
              <ThinkingBlock text={thinkingAtt.text} />
            </PreReplyFold>
          )}
          <Markdown text={m.content} />
          {files.length > 0 && <InlineArtifacts artifacts={files.map(fileAttToArtifact)} />}
          {cites.length > 0 && <Citations items={cites.map(citeAttToCitation)} />}
        </div>
        {timeStr && <div className="mono" style={{ fontSize: 10.5, color: 'var(--ink-300)', marginTop: 4 }}>{timeStr}</div>}
      </div>
    </div>
  )
}

function Hint({ text }: { text: string }) {
  return <div style={{ padding: '60px 8px', textAlign: 'center', fontSize: 13, color: 'var(--ink-400)' }}>{text}</div>
}
