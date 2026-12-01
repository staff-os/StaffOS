// taskList.tsx — 左栏与主内容区之间的任务列表栏：当前选中智能体名下的会话。
//
// 会话原本平铺在左栏里，单聊和群聊按最后消息时间混排。员工一多，左栏同时要装
// 「挑人」和「挑任务」两件事，谁的任务是谁的就看不出来了。拆成两栏之后：左栏选人，
// 这一栏列他名下的任务。
//
// 群组没有这一栏 —— 一个群就是一个群聊会话（见 AgentOSApp 的 GroupChatView），
// 没有「群组名下的任务列表」这种东西，硬造一栏只会是空的。
import { Icon } from './icons'
import { AgentAvatarWithStatus } from './agentStatus'
import { useWorkbenchStore } from '@/store/workbench'
import type { Agent, Conversation } from './data'

/**
 * 「执行中」角标。
 *
 * 智能体跑长任务时用户多半已经切去看别的任务了 —— 本端的流没断（会话仍在
 * streamingSessions 里），但列表上这条跟跑完的任务长得一模一样，回头找不着「刚才
 * 那个还在跑的」是哪条。跑动时用它顶掉时间那一格：时间对还在跑的任务没什么信息量，
 * 换成角标就不用再挤宽度。
 */
function RunningBadge() {
  return (
    <span
      title="任务执行中"
      style={{
        flex: 'none',
        display: 'inline-flex',
        alignItems: 'center',
        gap: 4,
        height: 17,
        padding: '0 6px',
        borderRadius: 6,
        background: 'rgba(0,186,136,0.1)',
        color: '#00BA88',
        fontSize: 11,
        fontWeight: 600,
      }}
    >
      <span
        style={{
          width: 6,
          height: 6,
          borderRadius: '50%',
          background: 'currentColor',
          animation: 'ncb-run-pulse 1.4s ease-in-out infinite',
        }}
      />
      执行中
    </span>
  )
}

function TaskRow({
  convo,
  active,
  hovered,
  menuOpen,
  pinned,
  running,
  editing,
  editValue,
  onHover,
  onOpen,
  onOpenMenu,
  onEditChange,
  onEditCommit,
  onEditCancel,
}: {
  convo: Conversation
  active: boolean
  hovered: boolean
  menuOpen: boolean
  pinned: boolean
  running: boolean
  editing: boolean
  editValue: string
  onHover: (id: string | null) => void
  onOpen: (id: string) => void
  onOpenMenu: (id: string, anchor: HTMLButtonElement) => void
  onEditChange: (v: string) => void
  onEditCommit: () => void
  onEditCancel: () => void
}) {
  const showDots = hovered || menuOpen
  return (
    <div
      onMouseEnter={() => onHover(convo.id)}
      onMouseLeave={() => onHover(null)}
      style={{
        position: 'relative',
        marginBottom: 5,
        borderRadius: 10,
        border: `1px solid ${active ? 'var(--line-2)' : 'transparent'}`,
        background: active ? '#fff' : showDots ? 'var(--hover)' : 'transparent',
        boxShadow: active ? 'var(--shadow-sm)' : 'none',
        transition: 'background .12s',
      }}
    >
      {editing ? (
        <input
          autoFocus
          value={editValue}
          onChange={(e) => onEditChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') onEditCommit()
            else if (e.key === 'Escape') onEditCancel()
          }}
          onBlur={onEditCommit}
          style={{
            width: 'calc(100% - 16px)',
            margin: '8px',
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
          onClick={() => onOpen(convo.id)}
          style={{
            width: '100%',
            display: 'block',
            padding: '9px 30px 9px 11px',
            border: 'none',
            borderRadius: 10,
            cursor: 'pointer',
            textAlign: 'left',
            background: 'transparent',
          }}
        >
          <span
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 5,
              maxWidth: '100%',
              fontSize: 13,
              fontWeight: active ? 600 : 500,
              color: 'var(--ink-900)',
              whiteSpace: 'nowrap',
              overflow: 'hidden',
            }}
          >
            {pinned && <Icon.Pin size={12} style={{ color: 'var(--ink-400)', flex: 'none' }} />}
            <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis' }}>{convo.title}</span>
          </span>
          <span style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 4 }}>
            <span
              style={{
                flex: 1,
                minWidth: 0,
                fontSize: 11.5,
                color: 'var(--ink-400)',
                whiteSpace: 'nowrap',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
              }}
            >
              {convo.last}
            </span>
            {running ? (
              <RunningBadge />
            ) : (
              <span className="mono" style={{ fontSize: 11, color: 'var(--ink-400)', flex: 'none' }}>
                {convo.time}
              </span>
            )}
          </span>
        </button>
      )}
      {showDots && !editing && (
        <button
          title="更多"
          onClick={(e) => {
            e.stopPropagation()
            onOpenMenu(convo.id, e.currentTarget)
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
}

export function TaskListColumn({
  agent,
  convos,
  activeConvo,
  pinned,
  hoverConvo,
  menuConvo,
  editConvo,
  editValue,
  onHover,
  onOpen,
  onOpenMenu,
  onEditChange,
  onEditCommit,
  onEditCancel,
  onNewTask,
  onManage,
}: {
  agent: Agent
  convos: Conversation[]
  activeConvo: string
  pinned: Record<string, boolean>
  hoverConvo: string | null
  menuConvo: string | null
  editConvo: string | null
  editValue: string
  onHover: (id: string | null) => void
  onOpen: (id: string) => void
  onOpenMenu: (id: string, anchor: HTMLButtonElement) => void
  onEditChange: (v: string) => void
  onEditCommit: () => void
  onEditCancel: () => void
  onNewTask: () => void
  onManage: () => void
}) {
  // 这一栏的其余入参都由 rail 往下传，唯独「哪些会话在跑」直接读 store：它变得比
  // 别的都勤（每开一轮、每收尾一轮都变），穿过 rail 传下来等于让整个左栏跟着重渲染。
  const streamingSessions = useWorkbenchStore((s) => s.streamingSessions)
  // 两个来源取并集：streamingSessions 是本端这一刻的流，刷新就没了；convo.running
  // 是后端按 run 状态算的，换个浏览器也认得，但要等下一次拉列表才更新。
  const isRunning = (c: Conversation) => streamingSessions.includes(c.id) || !!c.running
  const runningCount = convos.reduce((n, c) => (isRunning(c) ? n + 1 : n), 0)
  return (
    <section
      style={{
        width: 292,
        flex: 'none',
        background: 'var(--canvas)',
        borderRight: '1px solid var(--line)',
        display: 'flex',
        flexDirection: 'column',
        height: '100%',
        minHeight: 0,
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '14px 14px 12px', flex: 'none' }}>
        <AgentAvatarWithStatus agent={agent} size={30} radius={10} ring="var(--canvas)" />
        <span
          style={{
            flex: 1,
            minWidth: 0,
            fontSize: 15,
            fontWeight: 700,
            color: 'var(--ink-900)',
            whiteSpace: 'nowrap',
            overflow: 'hidden',
            textOverflow: 'ellipsis',
          }}
        >
          {agent.name}
        </span>
        <button
          onClick={onManage}
          title={agent.readOnly ? '查看智能体配置（只读）' : '管理该智能体'}
          style={{
            flex: 'none',
            display: 'inline-flex',
            alignItems: 'center',
            gap: 5,
            height: 26,
            padding: '0 8px',
            border: 'none',
            borderRadius: 7,
            background: 'transparent',
            color: 'var(--ink-500)',
            fontSize: 12.5,
            fontWeight: 500,
            cursor: 'pointer',
          }}
          onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--hover)')}
          onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
        >
          <Icon.Sliders size={14} />
          管理
        </button>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', padding: '0 14px 8px', flex: 'none' }}>
        <span style={{ flex: 1, minWidth: 0, fontSize: 12.5, color: 'var(--ink-500)' }}>
          {convos.length} 个任务
          {runningCount > 0 && (
            <span style={{ color: '#00BA88', fontWeight: 600 }}> · {runningCount} 个执行中</span>
          )}
        </span>
        <button
          onClick={onNewTask}
          style={{
            flex: 'none',
            display: 'inline-flex',
            alignItems: 'center',
            gap: 5,
            height: 26,
            padding: '0 8px',
            border: 'none',
            borderRadius: 7,
            background: 'transparent',
            color: 'var(--ink-700)',
            fontSize: 12.5,
            fontWeight: 500,
            cursor: 'pointer',
          }}
          onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--hover)')}
          onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
        >
          <Icon.Plus size={14} />
          新建
        </button>
      </div>

      <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '0 10px 14px' }}>
        {convos.length === 0 ? (
          <div style={{ padding: '30px 14px', textAlign: 'center', fontSize: 12.5, color: 'var(--ink-400)', lineHeight: 1.7 }}>
            还没有任务。
            <br />
            点上面的「新建」，交代一件要做的事。
          </div>
        ) : (
          convos.map((c) => (
            <TaskRow
              key={c.id}
              convo={c}
              active={activeConvo === c.id}
              hovered={hoverConvo === c.id}
              menuOpen={menuConvo === c.id}
              pinned={!!pinned[c.id]}
              running={isRunning(c)}
              editing={editConvo === c.id}
              editValue={editValue}
              onHover={onHover}
              onOpen={onOpen}
              onOpenMenu={onOpenMenu}
              onEditChange={onEditChange}
              onEditCommit={onEditCommit}
              onEditCancel={onEditCancel}
            />
          ))
        )}
      </div>
    </section>
  )
}
