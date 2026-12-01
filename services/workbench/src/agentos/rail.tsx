// rail.tsx — 左侧导航栏：品牌、项目切换、主菜单，以及「智能体 / 群组」两个标签下的挑人列表。
// 会话不在这里，挑中谁之后由 taskList.tsx 那一栏列他名下的任务。
import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import { Icon } from './icons'
import { Btn, Modal, Popover, UserAvatar } from './primitives'
import { AgentAvatarWithStatus } from './agentStatus'
import { useWorkbenchStore } from '@/store/workbench'
import { useAuthStore } from '@/stores/auth'
import { useTeamsStore } from './teamsStore'
import { useAgents, useConversations, useTeams } from './useAgentos'
import { DISPATCHER_AGENT, resolveDispatcher } from './dispatch/dispatcher'
import type { Agent, Conversation } from './data'
import { ProjectSwitcher } from './project/ProjectSwitcher'
import { TaskListColumn } from './taskList'
import { PanelLeftClose, PanelLeftOpen } from 'lucide-react'
import { api } from '@/lib/api'

export type View =
  | 'new'
  | 'chat'
  | 'agents'
  | 'market'
  // 'knowledge' 没有自己的页面了，市场页的知识库栏接手；留着是为了让 sessionStorage
  // 里的旧存档和 /knowledge 深链还能落到那一栏，而不是白屏。
  | 'knowledge'
  | 'skills'
  | 'channels'
  | 'team'
  | 'schedules'
  | 'admin'

/** 左栏下半部分的两个标签。 */
type RailTab = 'agents' | 'groups'

interface MenuItemDef {
  id: View
  label: string
  icon: keyof typeof Icon
  sub?: string
}

export function Rail({
  view,
  activeConvo,
  onNav,
  onOpenConvo,
  onOpenTeam,
  onCreateTeam,
  onNewTaskForAgent,
  onManageAgent,
  activeTeam,
  isAdmin,
  onLogout,
}: {
  view: View
  activeConvo: string
  onNav: (id: View) => void
  onOpenConvo: (cid: string) => void
  onOpenTeam: (tid: string) => void
  onCreateTeam: () => void
  onNewTaskForAgent: (agentId: string) => void
  /** 打开该智能体的配置面板（任务列表栏头部的「管理」）。 */
  onManageAgent: (agentId: string) => void
  activeTeam: string | null
  isAdmin: boolean
  onLogout: () => void
}) {
  const agents = useAgents()
  const conversations = useConversations()
  const teams = useTeams()
  const [railCollapsed, setRailCollapsed] = useState<boolean>(() => {
    try {
      return JSON.parse(localStorage.getItem('agentos_rail_collapsed') || 'false')
    } catch {
      return false
    }
  })
  const toggleRailCollapsed = () => {
    const next = !railCollapsed
    setRailCollapsed(next)
    try {
      localStorage.setItem('agentos_rail_collapsed', JSON.stringify(next))
    } catch {
      /* ignore */
    }
  }

  // 左栏下半部分：先挑人（智能体 / 群组），挑中的那位的任务列在右边那一栏。
  const [railTab, setRailTab] = useState<RailTab>('agents')
  const [pickedAgent, setPickedAgent] = useState<string | null>(null)

  // 会话行交互：悬停露出「…」、菜单、内联重命名、本地置顶。
  const [hoverConvo, setHoverConvo] = useState<string | null>(null)
  const [menuConvo, setMenuConvo] = useState<string | null>(null)
  const [editConvo, setEditConvo] = useState<string | null>(null)
  const [editValue, setEditValue] = useState('')
  const menuAnchorRef = useRef<HTMLButtonElement | null>(null)
  const [pinned, setPinned] = useState<Record<string, boolean>>(() => {
    try {
      return JSON.parse(localStorage.getItem('agentos_pinned') || '{}')
    } catch {
      return {}
    }
  })
  const persistPinned = (next: Record<string, boolean>) => {
    setPinned(next)
    try {
      localStorage.setItem('agentos_pinned', JSON.stringify(next))
    } catch {
      /* ignore */
    }
  }
  const togglePin = (id: string) => {
    persistPinned({ ...pinned, [id]: !pinned[id] })
    setMenuConvo(null)
  }
  const openConvoMenu = (id: string, anchor: HTMLButtonElement) => {
    menuAnchorRef.current = anchor
    setMenuConvo(id)
  }
  const startRename = (id: string, title: string) => {
    setEditConvo(id)
    setEditValue(title)
    setMenuConvo(null)
  }
  const commitRename = () => {
    if (editConvo) {
      const v = editValue.trim()
      if (v) void useWorkbenchStore.getState().renameSession(editConvo, v)
    }
    setEditConvo(null)
  }
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)
  const removeConvo = (id: string) => {
    setMenuConvo(null)
    setConfirmDeleteId(id)
  }
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const doDelete = async () => {
    if (!confirmDeleteId) return
    const id = confirmDeleteId
    setConfirmDeleteId(null)
    const ok = await useWorkbenchStore.getState().deleteSession(id)
    if (!ok) setDeleteError('删除失败，请稍后重试。')
  }

  // 群组行交互：悬停露出「…」、菜单、内联重命名、本地置顶。
  const [hoverTeam, setHoverTeam] = useState<string | null>(null)
  const [menuTeam, setMenuTeam] = useState<string | null>(null)
  const [editTeam, setEditTeam] = useState<string | null>(null)
  const [editTeamValue, setEditTeamValue] = useState('')
  const menuTeamAnchorRef = useRef<HTMLButtonElement | null>(null)
  const [teamPinned, setTeamPinned] = useState<Record<string, boolean>>(() => {
    try {
      return JSON.parse(localStorage.getItem('agentos_team_pinned') || '{}')
    } catch {
      return {}
    }
  })
  const persistTeamPinned = (next: Record<string, boolean>) => {
    setTeamPinned(next)
    try {
      localStorage.setItem('agentos_team_pinned', JSON.stringify(next))
    } catch {
      /* ignore */
    }
  }
  const toggleTeamPin = (id: string) => {
    persistTeamPinned({ ...teamPinned, [id]: !teamPinned[id] })
    setMenuTeam(null)
  }
  const openTeamMenu = (id: string, anchor: HTMLButtonElement) => {
    menuTeamAnchorRef.current = anchor
    setMenuTeam(id)
  }
  const startTeamRename = (id: string, name: string) => {
    setEditTeam(id)
    setEditTeamValue(name)
    setMenuTeam(null)
  }
  const commitTeamRename = async () => {
    if (editTeam) {
      const v = editTeamValue.trim()
      if (v) {
        try {
          await api.put(`/workspaces/${editTeam}`, { name: v })
          await useTeamsStore.getState().fetchTeams()
        } catch {
          /* 失败保持原样 */
        }
      }
    }
    setEditTeam(null)
  }
  const [confirmDeleteTeamId, setConfirmDeleteTeamId] = useState<string | null>(null)
  const [teamDeleteError, setTeamDeleteError] = useState<string | null>(null)
  const removeTeam = (id: string) => {
    setMenuTeam(null)
    setConfirmDeleteTeamId(id)
  }
  const doDeleteTeam = async () => {
    if (!confirmDeleteTeamId) return
    const id = confirmDeleteTeamId
    setConfirmDeleteTeamId(null)
    try {
      await api.delete(`/workspaces/${id}`)
      await useTeamsStore.getState().fetchTeams()
    } catch {
      setTeamDeleteError('删除失败，请稍后重试。')
    }
  }

  // 搜索弹窗
  const [searchOpen, setSearchOpen] = useState(false)

  // 底部用户菜单：管理端与退出登录都收在这里。原来两者各占一行，样式跟主菜单项
  // 一模一样却隔着整个会话列表放在底部；而且 isAdmin 决定管理端那一行在不在，
  // 管理员和普通成员看到的底部高度还不一样。
  const [userMenuOpen, setUserMenuOpen] = useState(false)
  const userAnchorRef = useRef<HTMLButtonElement | null>(null)
  const authUser = useAuthStore((s) => s.user)
  const userName = authUser?.name || authUser?.username || authUser?.email || '未登录'
  const userSub = authUser?.email || authUser?.username || ''

  // 全局快捷键 Cmd+K / Ctrl+K 打开搜索
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'k') {
        e.preventDefault()
        setSearchOpen(true)
      }
    }
    document.addEventListener('keydown', handler)
    return () => document.removeEventListener('keydown', handler)
  }, [])

  const menuConvoData = menuConvo ? conversations.find((c) => c.id === menuConvo) : null
  const menuTeamData = menuTeam ? teams.find((t) => t.id === menuTeam) : null

  // 菜单分两组：「工作」是在做的事，「智能体资源」是用来做事的东西。平铺时这两类
  // 挨在一起，扫一眼分不出层次。分组只是加了标题，没有新增任何入口。
  const menuGroups: { label: string; items: MenuItemDef[] }[] = [
    {
      label: '工作',
      items: [{ id: 'new', label: '新任务', icon: 'NewMsg' }],
    },
    {
      label: '智能体资源',
      items: [
        // 叫「智能体管理」而不是「智能体」：下面那个标签也叫智能体，一个是管理页、
        // 一个是挑人列表，同名挨在一起分不清。
        { id: 'agents', label: '智能体管理', icon: 'Agent' },
        // 知识库不再单列：技能 / MCP / SOP / 知识库四类资源都收在市场页里。
        { id: 'market', label: '智能体市场', icon: 'Skill' },
        // { id: 'skills', label: '插件', icon: 'Skill', sub: '技能 · MCP' },
        // { id: 'channels', label: '消息渠道', icon: 'Channel' },
      ],
    },
  ]

  // 通用助手：dispatch 会话的 agent 字段是占位 id，统一列表需要解析到真实实例。
  const assistant = useMemo(() => agents.find((a) => a.isGeneralAssistant), [agents])

  /** 智能体列表。通用助手置顶 —— 它是默认的对话对象，沉在中间每次都要找。 */
  const agentList = useMemo(
    () => [...agents].sort((a, b) => Number(!!b.isGeneralAssistant) - Number(!!a.isGeneralAssistant)),
    [agents],
  )
  /** 没挑人的时候是 null，右边那一栏跟着一起不出现。不默认落到第一位：那样「新任务」
   *  「知识库」这些页面旁边会一直挂着一份跟当前页面毫无关系的任务列表。 */
  const pickedAgentData = useMemo(
    () => (pickedAgent ? (agentList.find((a) => a.id === pickedAgent) ?? null) : null),
    [agentList, pickedAgent],
  )

  /** dispatch 会话的 agent 字段是占位 id，归属要解析到通用助手本体。 */
  const ownerOf = (c: Conversation) =>
    c.agent === DISPATCHER_AGENT.id && assistant ? assistant.id : c.agent

  /** 选中智能体名下的任务。排序沿用原来那份统一列表：置顶在前，再按最后活动时间倒序。 */
  const pickedConvos = useMemo(() => {
    if (!pickedAgentData) return []
    const mine = conversations.filter((c) => ownerOf(c) === pickedAgentData.id)
    return mine.sort((a, b) => {
      const pa = pinned[a.id] ? 1 : 0
      const pb = pinned[b.id] ? 1 : 0
      if (pa !== pb) return pb - pa
      // 活动时间优先取最后一条消息，没有消息就退回创建时间 —— 刚发出第一句话的新会话
      // 后端还没写 last_message_at，只认 lastMessageAt 会把它排到几十条历史之后。
      const ta = a.lastMessageAt ?? a.createdAt ?? null
      const tb = b.lastMessageAt ?? b.createdAt ?? null
      if (ta && tb) return tb.localeCompare(ta)
      if (ta) return -1
      if (tb) return 1
      return 0
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conversations, pickedAgentData, assistant, pinned])

  /** 打开的会话不属于当前选中的员工时（搜索跳转、分派转交），左栏跟着切过去，
   *  否则右边那栏列的是别人的任务，而高亮的那条根本不在里面。 */
  useEffect(() => {
    if (!activeConvo) return
    const c = conversations.find((x) => x.id === activeConvo)
    if (!c) return
    setRailTab('agents')
    setPickedAgent(ownerOf(c))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeConvo, conversations, assistant])

  return (
    <>
    <aside
      style={{
        width: railCollapsed ? 52 : 'var(--rail-w)',
        flex: 'none',
        background: 'var(--rail)',
        borderRight: '1px solid var(--line)',
        display: 'flex',
        flexDirection: 'column',
        height: '100%',
        transition: 'width .2s ease',
      }}
    >
      {/* 产品标识 + 折叠按钮 */}
      <div style={{
        display: 'flex',
        alignItems: 'center',
        gap: railCollapsed ? 4 : 10,
        padding: railCollapsed ? '12px 0 8px' : '12px 14px 8px',
        justifyContent: railCollapsed ? 'center' : 'flex-start',
      }}>
        {!railCollapsed && (
          <div style={{
            width: 30, height: 30, borderRadius: 8,
            background: 'var(--accent)', color: '#fff',
            display: 'flex', alignItems: 'center', justifyContent: 'center', flex: 'none',
          }}>
            <Icon.Agent size={17} />
          </div>
        )}
        {!railCollapsed && (
          <span style={{ flex: 1, fontSize: 15, fontWeight: 700, color: 'var(--ink-900)' }}>
            智能体平台
          </span>
        )}
        {/* 搜索入口 — 紧贴折叠按钮左侧，图标按钮（折叠态隐藏） */}
        {!railCollapsed && (
          <button
            onClick={() => setSearchOpen(true)}
            title="搜索 (⌘K)"
            style={{
              width: 28, height: 28, border: 'none', borderRadius: 7,
              background: 'transparent', color: 'var(--ink-500)',
              display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
              cursor: 'pointer', flex: 'none',
            }}
            onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--hover)' }}
            onMouseLeave={(e) => { e.currentTarget.style.background = 'transparent' }}
          >
            <Icon.Search size={17} style={{ color: 'var(--ink-500)' }} />
          </button>
        )}
        <button
          onClick={toggleRailCollapsed}
          title={railCollapsed ? '展开侧栏' : '折叠侧栏'}
          style={{
            width: 28, height: 28, border: 'none', borderRadius: 7,
            background: 'transparent', color: 'var(--ink-500)',
            display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
            cursor: 'pointer', flex: 'none',
          }}
          onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--hover)' }}
          onMouseLeave={(e) => { e.currentTarget.style.background = 'transparent' }}
        >
          {railCollapsed ? <PanelLeftOpen size={17} /> : <PanelLeftClose size={17} />}
        </button>
      </div>

      {/* 项目（工作空间）切换器 */}
      {!railCollapsed && <ProjectSwitcher />}

      {/* menu */}
      <nav style={{ padding: railCollapsed ? '10px 6px 6px' : '4px 10px 6px', flex: 'none' }}>
        {menuGroups.map((g) => (
          <Fragment key={g.label}>
            {!railCollapsed && (
              <div
                style={{
                  padding: '12px 10px 5px',
                  fontSize: 11.5,
                  fontWeight: 600,
                  color: 'var(--ink-400)',
                  letterSpacing: '.04em',
                }}
              >
                {g.label}
              </div>
            )}
            {g.items.map((m) => {
          const active = view === m.id
          const Glyph = Icon[m.icon]
          return (
            <Fragment key={m.id}>
            <button
              onClick={() => {
                // 换页就把人放下：任务栏列的是某位员工名下的任务，跟知识库这些页面没关系。
                setPickedAgent(null)
                onNav(m.id)
              }}
              title={railCollapsed ? m.label : undefined}
              style={{
                width: '100%',
                display: 'flex',
                alignItems: 'center',
                justifyContent: railCollapsed ? 'center' : 'flex-start',
                gap: railCollapsed ? 0 : 11,
                padding: railCollapsed ? '9px 0' : '9px 10px',
                marginBottom: 2,
                border: 'none',
                borderRadius: railCollapsed ? 8 : 9,
                cursor: 'pointer',
                textAlign: 'left',
                background: active ? 'var(--active)' : 'transparent',
                color: 'var(--ink-900)',
                transition: 'background .12s',
              }}
              onMouseEnter={(e) => {
                if (!active) e.currentTarget.style.background = 'var(--hover)'
              }}
              onMouseLeave={(e) => {
                if (!active) e.currentTarget.style.background = 'transparent'
              }}
            >
              <Glyph size={19} style={{ color: active ? 'var(--ink-900)' : 'var(--ink-600)' }} />
              {!railCollapsed && (
                <span style={{ fontSize: 14, fontWeight: active ? 600 : 500, flex: 1 }}>{m.label}</span>
              )}
              {!railCollapsed && m.sub && (
                <span style={{ fontSize: 10.5, color: 'var(--ink-400)' }} className="mono">
                  {m.sub}
                </span>
              )}
            </button>
            </Fragment>
          )
            })}
          </Fragment>
        ))}
      </nav>

      {/* 智能体 / 群组 双标签 —— 左栏下半部分只负责「挑人」，挑完在右边那栏挑任务。
          原来这里平铺的是所有会话，单聊群聊按时间混排：员工一多，谁的任务是谁的就看不出来了。 */}
      {!railCollapsed && (
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 18,
            padding: '10px 12px 0',
            borderBottom: '1px solid var(--line)',
            flex: 'none',
          }}
        >
          {(
            [
              ['agents', '智能体', agentList.length],
              ['groups', '群组', teams.length],
            ] as [RailTab, string, number][]
          ).map(([id, label, n]) => {
            const on = railTab === id
            return (
              <button
                key={id}
                onClick={() => setRailTab(id)}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 6,
                  padding: '0 0 9px',
                  marginBottom: -1,
                  border: 'none',
                  borderBottom: `2px solid ${on ? 'var(--ink-900)' : 'transparent'}`,
                  background: 'transparent',
                  cursor: 'pointer',
                  fontSize: 13.5,
                  fontWeight: on ? 600 : 500,
                  color: on ? 'var(--ink-900)' : 'var(--ink-500)',
                  transition: 'color .12s',
                }}
              >
                {label}
                <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)' }}>
                  {n}
                </span>
              </button>
            )
          })}
        </div>
      )}

      {/* 新建入口 + 搜索。新建按当前标签走：智能体标签下去建员工，群组标签下建群。 */}
      {!railCollapsed && (
        <div style={{ display: 'flex', gap: 8, padding: '10px 10px 8px', flex: 'none' }}>
          <button
            onClick={() => {
              if (railTab === 'agents') {
                setPickedAgent(null)
                onNav('agents')
              } else onCreateTeam()
            }}
            style={{
              flex: 1,
              minWidth: 0,
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: 7,
              height: 34,
              border: '1px solid var(--line-2)',
              borderRadius: 9,
              background: 'transparent',
              color: 'var(--ink-700)',
              fontSize: 13,
              fontWeight: 500,
              cursor: 'pointer',
              transition: 'background .12s',
            }}
            onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--hover)' }}
            onMouseLeave={(e) => { e.currentTarget.style.background = 'transparent' }}
          >
            <Icon.Plus size={15} />
            {railTab === 'agents' ? '新建智能体' : '新建群组'}
          </button>
          <button
            onClick={() => setSearchOpen(true)}
            title="搜索任务 (⌘K)"
            style={{
              width: 34,
              height: 34,
              flex: 'none',
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              border: '1px solid var(--line-2)',
              borderRadius: 9,
              background: 'transparent',
              color: 'var(--ink-500)',
              cursor: 'pointer',
              transition: 'background .12s',
            }}
            onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--hover)' }}
            onMouseLeave={(e) => { e.currentTarget.style.background = 'transparent' }}
          >
            <Icon.Search size={15} />
          </button>
        </div>
      )}

      {/* 列表：智能体或群组（折叠态整块隐藏，跟原来一致） */}
      {!railCollapsed && (
        <div style={{ flex: 1, overflowY: 'auto', padding: '0 10px 16px' }}>
          {railTab === 'agents' &&
            agentList.map((a) => {
              const on = pickedAgentData?.id === a.id
              return (
                <button
                  key={a.id}
                  onClick={() => setPickedAgent(a.id)}
                  style={{
                    width: '100%',
                    display: 'flex',
                    alignItems: 'center',
                    gap: 10,
                    padding: '8px 10px',
                    marginBottom: 1,
                    border: 'none',
                    borderRadius: 9,
                    cursor: 'pointer',
                    textAlign: 'left',
                    background: on ? 'var(--active)' : 'transparent',
                    transition: 'background .12s',
                  }}
                  onMouseEnter={(e) => { if (!on) e.currentTarget.style.background = 'var(--hover)' }}
                  onMouseLeave={(e) => { if (!on) e.currentTarget.style.background = 'transparent' }}
                >
                  <AgentAvatarWithStatus agent={a} size={30} radius={10} ring="var(--rail)" />
                  <span style={{ flex: 1, minWidth: 0 }}>
                    <span
                      style={{
                        display: 'block',
                        fontSize: 13.5,
                        fontWeight: on ? 600 : 500,
                        color: 'var(--ink-900)',
                        whiteSpace: 'nowrap',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                      }}
                    >
                      {a.name}
                    </span>
                    <span
                      style={{
                        display: 'block',
                        fontSize: 11.5,
                        color: 'var(--ink-400)',
                        whiteSpace: 'nowrap',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                      }}
                    >
                      {a.tagline || a.desc}
                    </span>
                  </span>
                </button>
              )
            })}

          {railTab === 'groups' &&
            teams.map((t) => {
              const on = view === 'team' && activeTeam === t.id
              const showTeamDots = hoverTeam === t.id || menuTeam === t.id
              const teamEditing = editTeam === t.id
              const isPinned = !!teamPinned[t.id]
              return (
                <div
                  key={t.id}
                  onMouseEnter={() => setHoverTeam(t.id)}
                  onMouseLeave={() => setHoverTeam(null)}
                  style={{
                    position: 'relative',
                    marginBottom: 1,
                    borderRadius: 9,
                    background: on ? 'var(--active)' : showTeamDots ? 'var(--hover)' : 'transparent',
                  }}
                >
                  {teamEditing ? (
                    <input
                      autoFocus
                      value={editTeamValue}
                      onChange={(e) => setEditTeamValue(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') void commitTeamRename()
                        else if (e.key === 'Escape') setEditTeam(null)
                      }}
                      onBlur={() => void commitTeamRename()}
                      style={{
                        width: 'calc(100% - 16px)',
                        margin: '6px 8px',
                        boxSizing: 'border-box',
                        height: 30,
                        border: '1px solid var(--ink-300)',
                        borderRadius: 7,
                        padding: '0 9px',
                        fontSize: 13,
                        color: 'var(--ink-900)',
                        outline: 'none',
                        background: '#fff',
                        fontFamily: 'var(--font-sans)',
                      }}
                    />
                  ) : (
                    <button
                      onClick={() => onOpenTeam(t.id)}
                      style={{
                        width: '100%',
                        display: 'flex',
                        alignItems: 'center',
                        gap: 10,
                        padding: '8px 30px 8px 10px',
                        border: 'none',
                        borderRadius: 9,
                        cursor: 'pointer',
                        textAlign: 'left',
                        background: 'transparent',
                      }}
                    >
                      <span
                        style={{
                          width: 30,
                          height: 30,
                          borderRadius: 10,
                          background: 'var(--accent)',
                          color: '#fff',
                          display: 'inline-flex',
                          alignItems: 'center',
                          justifyContent: 'center',
                          flex: 'none',
                        }}
                      >
                        <Icon.Team size={17} sw={1.8} />
                      </span>
                      <span style={{ flex: 1, minWidth: 0 }}>
                        <span
                          style={{
                            display: 'flex',
                            alignItems: 'center',
                            gap: 5,
                            fontSize: 13.5,
                            fontWeight: on ? 600 : 500,
                            color: 'var(--ink-900)',
                            whiteSpace: 'nowrap',
                            overflow: 'hidden',
                          }}
                        >
                          {isPinned && <Icon.Pin size={12} style={{ color: 'var(--ink-400)', flex: 'none' }} />}
                          <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis' }}>{t.name}</span>
                        </span>
                        <span
                          style={{
                            display: 'block',
                            fontSize: 11.5,
                            color: 'var(--ink-400)',
                            whiteSpace: 'nowrap',
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                          }}
                        >
                          {t.memberCount} 名成员
                        </span>
                      </span>
                    </button>
                  )}
                  {showTeamDots && !teamEditing && (
                    <button
                      title="更多"
                      onClick={(e) => {
                        e.stopPropagation()
                        openTeamMenu(t.id, e.currentTarget)
                      }}
                      style={{
                        position: 'absolute',
                        right: 6,
                        top: 8,
                        width: 24,
                        height: 24,
                        border: 'none',
                        borderRadius: 6,
                        background: 'transparent',
                        color: 'var(--ink-400)',
                        display: 'inline-flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        cursor: 'pointer',
                      }}
                      onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--active)')}
                      onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
                    >
                      <Icon.Dots size={16} />
                    </button>
                  )}
                </div>
              )
            })}

          {railTab === 'groups' && teams.length === 0 && (
            <div style={{ padding: '24px 12px', textAlign: 'center', fontSize: 12.5, color: 'var(--ink-400)', lineHeight: 1.7 }}>
              还没有群组。
              <br />
              把几位员工编成一队，让他们一起干一件事。
            </div>
          )}
        </div>
      )}

      {/* 当前用户 —— 管理端与退出登录收在这一行的菜单里 */}
      <div style={{ borderTop: '1px solid var(--line)', padding: railCollapsed ? '8px 6px' : '8px 10px', marginTop: railCollapsed ? 'auto' : 0 }}>
        <button
          ref={userAnchorRef}
          onClick={() => setUserMenuOpen((v) => !v)}
          title={railCollapsed ? userName : undefined}
          style={{
            width: '100%',
            display: 'flex',
            alignItems: 'center',
            justifyContent: railCollapsed ? 'center' : 'flex-start',
            gap: railCollapsed ? 0 : 10,
            padding: railCollapsed ? '9px 0' : '8px 10px',
            border: 'none',
            borderRadius: railCollapsed ? 8 : 9,
            cursor: 'pointer',
            textAlign: 'left',
            // 停在管理端时这一行保持高亮 —— 原来那个入口自己会亮，收进菜单后
            // 「我现在在后台」这条反馈得由锚点行接着给。
            background: userMenuOpen || view === 'admin' ? 'var(--active)' : 'transparent',
            transition: 'background .12s',
          }}
          onMouseEnter={(e) => {
            if (!userMenuOpen && view !== 'admin') e.currentTarget.style.background = 'var(--hover)'
          }}
          onMouseLeave={(e) => {
            if (!userMenuOpen && view !== 'admin') e.currentTarget.style.background = 'transparent'
          }}
        >
          <UserAvatar name={userName} avatarUrl={authUser?.avatar_url} size={26} />
          {!railCollapsed && (
            <span style={{ flex: 1, minWidth: 0 }}>
              <span
                style={{
                  display: 'block',
                  fontSize: 13,
                  fontWeight: 600,
                  color: 'var(--ink-900)',
                  whiteSpace: 'nowrap',
                  overflow: 'hidden',
                  textOverflow: 'ellipsis',
                }}
              >
                {userName}
              </span>
              {userSub && (
                <span
                  style={{
                    display: 'block',
                    fontSize: 11,
                    color: 'var(--ink-400)',
                    whiteSpace: 'nowrap',
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                  }}
                >
                  {userSub}
                </span>
              )}
            </span>
          )}
          {!railCollapsed && <Icon.Dots size={16} style={{ color: 'var(--ink-400)', flex: 'none' }} />}
        </button>
      </div>

      {/* 用户菜单：管理端（仅管理员）/ 退出登录 */}
      <Popover
        open={userMenuOpen}
        onClose={() => setUserMenuOpen(false)}
        anchorRef={userAnchorRef}
        align="left"
        width={200}
        offset={6}
      >
        {isAdmin && (
          <MenuRow
            icon="Shield"
            label="管理端"
            onClick={() => {
              setUserMenuOpen(false)
              onNav('admin')
            }}
          />
        )}
        <MenuRow
          icon="Logout"
          label="退出登录"
          onClick={() => {
            setUserMenuOpen(false)
            onLogout()
          }}
        />
      </Popover>

      {/* 会话「…」菜单：置顶 / 重命名 / 保存为群组（仅调度会话）/ 删除 */}
      <Popover open={!!menuConvo} onClose={() => setMenuConvo(null)} anchorRef={menuAnchorRef} align="left" width={168} offset={4}>
        {menuConvoData && (
          <>
            <MenuRow
              icon="Pin"
              label={pinned[menuConvoData.id] ? '取消置顶' : '置顶'}
              onClick={() => togglePin(menuConvoData.id)}
            />
            <MenuRow icon="Edit" label="重命名" onClick={() => startRename(menuConvoData.id, menuConvoData.title)} />
            <MenuRow icon="Trash" label="删除" danger onClick={() => removeConvo(menuConvoData.id)} />
          </>
        )}
      </Popover>


      {/* 删除会话确认弹窗 */}
      <Modal open={!!confirmDeleteId} onClose={() => setConfirmDeleteId(null)} width={380}>
        <div style={{ padding: '24px 24px 18px' }}>
          <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink-900)', marginBottom: 8 }}>删除任务</div>
          <div style={{ fontSize: 13.5, color: 'var(--ink-500)', lineHeight: 1.6 }}>确定删除该任务？此操作不可撤销。</div>
        </div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, padding: '0 24px 20px' }}>
          <Btn variant="ghost" size="sm" onClick={() => setConfirmDeleteId(null)}>取消</Btn>
          <Btn variant="primary" size="sm" onClick={doDelete} style={{ background: 'var(--danger)', borderColor: 'var(--danger)' }}>删除</Btn>
        </div>
      </Modal>

      {/* 删除失败提示 */}
      <Modal open={!!deleteError} onClose={() => setDeleteError(null)} width={380}>
        <div style={{ padding: '24px 24px 18px' }}>
          <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink-900)', marginBottom: 8 }}>删除失败</div>
          <div style={{ fontSize: 13.5, color: 'var(--ink-500)', lineHeight: 1.6 }}>{deleteError}</div>
        </div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, padding: '0 24px 20px' }}>
          <Btn variant="primary" size="sm" onClick={() => setDeleteError(null)}>知道了</Btn>
        </div>
      </Modal>

      {/* 群组「…」菜单：置顶 / 重命名 / 删除 */}
      <Popover open={!!menuTeam} onClose={() => setMenuTeam(null)} anchorRef={menuTeamAnchorRef} align="left" width={168} offset={4}>
        {menuTeamData && (
          <>
            <MenuRow
              icon="Pin"
              label={teamPinned[menuTeamData.id] ? '取消置顶' : '置顶'}
              onClick={() => toggleTeamPin(menuTeamData.id)}
            />
            <MenuRow icon="Edit" label="重命名" onClick={() => startTeamRename(menuTeamData.id, menuTeamData.name)} />
            <MenuRow icon="Trash" label="删除" danger onClick={() => removeTeam(menuTeamData.id)} />
          </>
        )}
      </Popover>

      {/* 删除群组确认弹窗 */}
      <Modal open={!!confirmDeleteTeamId} onClose={() => setConfirmDeleteTeamId(null)} width={380}>
        <div style={{ padding: '24px 24px 18px' }}>
          <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink-900)', marginBottom: 8 }}>删除群组</div>
          <div style={{ fontSize: 13.5, color: 'var(--ink-500)', lineHeight: 1.6 }}>确定删除该群组？群组中的对话记录和任务将被移除，此操作不可撤销。</div>
        </div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, padding: '0 24px 20px' }}>
          <Btn variant="ghost" size="sm" onClick={() => setConfirmDeleteTeamId(null)}>取消</Btn>
          <Btn variant="primary" size="sm" onClick={doDeleteTeam} style={{ background: 'var(--danger)', borderColor: 'var(--danger)' }}>删除</Btn>
        </div>
      </Modal>

      {/* 群组删除失败提示 */}
      <Modal open={!!teamDeleteError} onClose={() => setTeamDeleteError(null)} width={380}>
        <div style={{ padding: '24px 24px 18px' }}>
          <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink-900)', marginBottom: 8 }}>删除失败</div>
          <div style={{ fontSize: 13.5, color: 'var(--ink-500)', lineHeight: 1.6 }}>{teamDeleteError}</div>
        </div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, padding: '0 24px 20px' }}>
          <Btn variant="primary" size="sm" onClick={() => setTeamDeleteError(null)}>知道了</Btn>
        </div>
      </Modal>

      {/* 任务搜索弹窗 */}
      <SearchModal
        open={searchOpen}
        onClose={() => setSearchOpen(false)}
        agents={agents}
        onOpenConvo={(id) => {
          setSearchOpen(false)
          onOpenConvo(id)
        }}
      />
    </aside>

    {/* 任务列表栏：选中智能体名下的会话。群组没有这一栏 —— 一个群就是一个群聊会话，
        列表里只会有它自己。 */}
    {railTab === 'agents' && pickedAgentData && (
      <TaskListColumn
        agent={pickedAgentData}
        convos={pickedConvos}
        activeConvo={view === 'chat' ? activeConvo : ''}
        pinned={pinned}
        hoverConvo={hoverConvo}
        menuConvo={menuConvo}
        editConvo={editConvo}
        editValue={editValue}
        onHover={setHoverConvo}
        onOpen={onOpenConvo}
        onOpenMenu={openConvoMenu}
        onEditChange={setEditValue}
        onEditCommit={commitRename}
        onEditCancel={() => setEditConvo(null)}
        onNewTask={() => onNewTaskForAgent(pickedAgentData.id)}
        onManage={() => onManageAgent(pickedAgentData.id)}
      />
    )}
    </>
  )
}

// ── 搜索弹窗 ──────────────────────────────────────────────

interface SearchResult {
  id: string
  title: string
  status: string
  kind: string
  instance_id: string | null
  instance_display_name: string | null
  instance_avatar_url: string | null
  instance_theme_color: string | null
  last_message_preview: string | null
  last_message_at: string | null
  created_at: string
  match_type: 'title' | 'message'
  snippet: string | null
  matched_at: string | null
}

function SearchModal({
  open,
  onClose,
  agents,
  onOpenConvo,
}: {
  open: boolean
  onClose: () => void
  agents: Agent[]
  onOpenConvo: (id: string) => void
}) {
  const [query, setQuery] = useState('')
  const [selectedIndex, setSelectedIndex] = useState(0)
  const [results, setResults] = useState<SearchResult[]>([])
  const [loading, setLoading] = useState(false)
  const [total, setTotal] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)
  const abortRef = useRef<AbortController | null>(null)

  // 打开时自动聚焦输入框，并重置查询
  useEffect(() => {
    if (open) {
      setQuery('')
      setSelectedIndex(0)
      setLoading(true)
      requestAnimationFrame(() => inputRef.current?.focus())
    }
  }, [open])

  // 防抖搜索 — 空查询时加载最近会话（按时间逆序），有查询时走搜索 API
  useEffect(() => {
    if (!open) return
    const q = query.trim()
    abortRef.current?.abort()
    const ctrl = new AbortController()
    abortRef.current = ctrl
    if (!q) {
      // 空查询：加载最近会话列表（后端已按 last_message_at desc 排序）
      setLoading(true)
      ;(async () => {
        try {
          const res = await api.get<{ sessions: SearchResult[]; total: number }>(
            `/workbench/sessions?page=1&page_size=20`,
          )
          if (ctrl.signal.aborted) return
          const sessions = (res.data?.sessions ?? []).map((s) => ({
            ...s,
            match_type: 'title' as const,
            snippet: null,
            matched_at: null,
          }))
          setResults(sessions)
          setTotal(res.data?.total ?? 0)
          setSelectedIndex(0)
        } catch {
          if (!ctrl.signal.aborted) {
            setResults([])
            setTotal(0)
          }
        } finally {
          if (!ctrl.signal.aborted) setLoading(false)
        }
      })()
      return
    }
    // 有关键词：防抖后调用搜索 API
    setLoading(true)
    const timer = setTimeout(async () => {
      try {
        const res = await api.get<{ results: SearchResult[]; total: number }>(
          `/workbench/sessions/search?q=${encodeURIComponent(q)}&page=1&page_size=20`,
        )
        if (ctrl.signal.aborted) return
        setResults(res.data?.results ?? [])
        setTotal(res.data?.total ?? 0)
        setSelectedIndex(0)
      } catch {
        if (!ctrl.signal.aborted) {
          setResults([])
          setTotal(0)
        }
      } finally {
        if (!ctrl.signal.aborted) setLoading(false)
      }
    }, 300)
    return () => clearTimeout(timer)
  }, [query, open])

  const agentById = useMemo(() => {
    const m = new Map<string, Agent>(agents.map((a) => [a.id, a]))
    // 历史 dispatch 会话按 `__dispatcher__` 落的库：解析成通用助手的真实实例，
    // 实例还没到手时才落到占位卡。
    m.set(DISPATCHER_AGENT.id, resolveDispatcher(agents))
    return m
  }, [agents])

  // 选中索引不越界
  useEffect(() => {
    if (selectedIndex >= results.length) setSelectedIndex(0)
  }, [results.length, selectedIndex])

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setSelectedIndex((i) => Math.min(i + 1, results.length - 1))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setSelectedIndex((i) => Math.max(i - 1, 0))
    } else if (e.key === 'Enter') {
      e.preventDefault()
      const target = results[selectedIndex]
      if (target) onOpenConvo(target.id)
    }
  }

  // 格式化时间
  const fmtTime = (iso: string | null) => {
    if (!iso) return ''
    const d = new Date(iso)
    const now = new Date()
    const diff = now.getTime() - d.getTime()
    const min = Math.floor(diff / 60000)
    if (min < 1) return '刚刚'
    if (min < 60) return `${min}分钟前`
    const hr = Math.floor(min / 60)
    if (hr < 24) return `${hr}小时前`
    const day = Math.floor(hr / 24)
    if (day < 7) return `${day}天前`
    return `${d.getMonth() + 1}/${d.getDate()}`
  }

  return (
    <Modal open={open} onClose={onClose} width={520}>
      <div style={{ padding: '16px 20px 12px' }}>
        {/* 搜索输入框 */}
        <div style={{
          display: 'flex',
          alignItems: 'center',
          gap: 10,
          padding: '10px 12px',
          borderRadius: 10,
          background: 'var(--hover)',
          border: '1px solid var(--line-2)',
        }}>
          <Icon.Search size={18} style={{ color: 'var(--ink-400)', flex: 'none' }} />
          <input
            ref={inputRef}
            value={query}
            onChange={(e) => { setQuery(e.target.value); setSelectedIndex(0) }}
            onKeyDown={handleKeyDown}
            placeholder="搜索任务标题或消息内容…"
            style={{
              flex: 1,
              border: 'none',
              outline: 'none',
              background: 'transparent',
              fontSize: 14.5,
              color: 'var(--ink-900)',
              fontFamily: 'var(--font-sans)',
            }}
          />
          {loading && (
            <span style={{ width: 14, height: 14, border: '2px solid var(--ink-300)', borderTopColor: 'var(--ink-600)', borderRadius: '50%', animation: 'wbv2-spin 0.6s linear infinite', flex: 'none' }} />
          )}
          {!loading && query && (
            <button
              onClick={() => { setQuery(''); inputRef.current?.focus() }}
              style={{
                border: 'none',
                background: 'transparent',
                color: 'var(--ink-400)',
                cursor: 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
                justifyContent: 'center',
                padding: 0,
              }}
            >
              <Icon.Close size={16} />
            </button>
          )}
        </div>
      </div>

      {/* 搜索结果列表 */}
      <div style={{ maxHeight: 400, overflowY: 'auto', padding: '0 8px 8px' }}>
        {loading && results.length === 0 ? (
          <div style={{ padding: '40px 20px', textAlign: 'center', color: 'var(--ink-400)', fontSize: 13.5 }}>
            {query.trim() ? '搜索中…' : '加载中…'}
          </div>
        ) : results.length === 0 ? (
          <div style={{ padding: '40px 20px', textAlign: 'center', color: 'var(--ink-400)', fontSize: 13.5 }}>
            {query.trim() ? `没有找到与「${query}」相关的任务` : '暂无任务记录'}
          </div>
        ) : (
          results.map((r, idx) => {
            const agent = r.instance_id ? agentById.get(r.instance_id) : undefined
            const selected = idx === selectedIndex
            const preview = r.snippet || r.last_message_preview || ''
            return (
              <button
                key={r.id}
                onClick={() => onOpenConvo(r.id)}
                onMouseEnter={() => setSelectedIndex(idx)}
                style={{
                  width: '100%',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 10,
                  padding: '9px 10px',
                  marginBottom: 1,
                  border: 'none',
                  borderRadius: 9,
                  cursor: 'pointer',
                  textAlign: 'left',
                  background: selected ? 'var(--active)' : 'transparent',
                  transition: 'background .1s',
                }}
              >
                {agent && <AgentAvatarWithStatus agent={agent} size={26} radius={7} />}
                <span style={{ flex: 1, minWidth: 0 }}>
                  <span style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: 6,
                    fontSize: 13.5,
                    fontWeight: 500,
                    color: 'var(--ink-900)',
                    whiteSpace: 'nowrap',
                    overflow: 'hidden',
                  }}>
                    <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{r.title}</span>
                    {r.match_type === 'message' && (
                      <span style={{ fontSize: 10, color: 'var(--accent)', border: '1px solid var(--accent)', borderRadius: 3, padding: '0 3px', flex: 'none', opacity: 0.7 }}>
                        消息命中
                      </span>
                    )}
                    {agent && (
                      <span style={{ fontSize: 11, color: 'var(--ink-400)', flex: 'none' }}>{agent.name}</span>
                    )}
                  </span>
                  <span style={{
                    display: 'block',
                    fontSize: 12,
                    color: 'var(--ink-400)',
                    whiteSpace: 'nowrap',
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    marginTop: 1,
                  }}>
                    {preview}
                  </span>
                </span>
                <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)', flex: 'none' }}>
                  {fmtTime(r.matched_at || r.last_message_at || r.created_at)}
                </span>
              </button>
            )
          })
        )}
      </div>

      {/* 底部提示 */}
      <div style={{
        borderTop: '1px solid var(--line)',
        padding: '8px 20px',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        fontSize: 11.5,
        color: 'var(--ink-400)',
      }}>
        <span>↑↓ 导航 · Enter 打开 · Esc 关闭</span>
        <span>{query.trim() ? `${total} 个结果` : `${total} 个任务`}</span>
      </div>
    </Modal>
  )
}

function MenuRow({
  icon,
  label,
  danger,
  onClick,
}: {
  icon: keyof typeof Icon
  label: string
  danger?: boolean
  onClick: () => void
}) {
  const G = Icon[icon]
  const color = danger ? 'var(--danger)' : 'var(--ink-700)'
  return (
    <button
      onClick={onClick}
      style={{
        width: '100%',
        display: 'flex',
        alignItems: 'center',
        gap: 10,
        padding: '8px 10px',
        border: 'none',
        borderRadius: 8,
        background: 'transparent',
        cursor: 'pointer',
        textAlign: 'left',
        color,
        fontSize: 13.5,
        fontWeight: 500,
      }}
      onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--hover)')}
      onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
    >
      <G size={16} style={{ color, flex: 'none' }} />
      {label}
    </button>
  )
}
