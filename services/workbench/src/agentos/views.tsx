// views.tsx — 新消息 / 智能体列表 / 插件管理 / 团队 / 渠道 页面
// 忠实移植自 handoff views.jsx 的页面部分（modal 见 modals.tsx）。
import { useState, type ReactNode } from 'react'
import { Icon } from './icons'
import { Avatar, Btn, Modal } from './primitives'
import { AgentAvatarWithStatus, AgentStatusBadge, statusMeta } from './agentStatus'
import { type Agent } from './data'

// 对话框下方初始化的三个快捷入口（固定）：技能创建 / 数据分析 / 运维支撑。
const QUICK_STARTS: { title: string; prompt: string }[] = [
  { title: '技能创建', prompt: '我想用 skill-creator 创建一个新技能，用来沉淀一套可复用的工作方法。这个技能需要实现的目标是：' },
  { title: '数据分析', prompt: '这是我们上月的销售数据，帮我按区域做一个营收对比图' },
  { title: '运维支撑', prompt: '给我制定故障应急响应流程' },
]
import { useAgents, useSkills } from './useAgentos'

/* ════════════════════════════════════════════════════════
   新消息 — 初始对话页
   ════════════════════════════════════════════════════════ */
export function NewMessageView({
  agents,
  agentId,
  setAgentId,
  composer,
  onQuickPrompt,
}: {
  agents: Agent[]
  agentId: string
  setAgentId: (id: string) => void
  composer: ReactNode
  onQuickPrompt: (prompt: string) => void
}) {
  // 页头永远有一张脸：默认是通用助手（由调用方在引导完成后预选）。没有「先无身份、
  // 后选人」的中间态 —— 那会让用户刚落笔就看见整页换人。
  const ag = agents.find((a) => a.id === agentId) || agents[0]
  const [openSwitch, setOpenSwitch] = useState(false)
  const [switchQuery, setSwitchQuery] = useState('')
  const [showQuick, setShowQuick] = useState(true)
  const closeSwitch = () => {
    setOpenSwitch(false)
    setSwitchQuery('')
  }
  const filteredAgents = (() => {
    const q = switchQuery.trim().toLowerCase()
    const hit = q
      ? agents.filter((a) => [a.name, a.desc, a.tagline].some((s) => (s || '').toLowerCase().includes(q)))
      : agents
    // 通用助手置顶：它接替了原来的「自动分派」项 —— 想让系统判断由谁来做，选它就是。
    // 实例列表本身按创建时间倒序，不置顶的话这个默认入口会沉到中间。
    return [...hit].sort((a, b) => Number(!!b.isGeneralAssistant) - Number(!!a.isGeneralAssistant))
  })()
  if (agents.length === 0) {
    return (
      <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--ink-400)', fontSize: 14 }}>
        暂无可用的 AI 员工，请先在「智能体」中创建或开通。
      </div>
    )
  }

  return (
    <div style={{ flex: 1, minWidth: 0, height: '100%', overflowY: 'auto', display: 'flex', flexDirection: 'column' }}>
      <div
        style={{
          flex: 1,
          display: 'flex',
          flexDirection: 'column',
          justifyContent: 'center',
          maxWidth: 760,
          width: '100%',
          margin: '0 auto',
          padding: '40px 28px',
        }}
      >
        {/* 页头：当前对话对象的员工卡（默认通用助手） */}
        <div style={{ display: 'flex', alignItems: 'flex-start', gap: 16, marginBottom: 22 }}>
          <Avatar agent={ag} size={56} radius={15} />
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 23, fontWeight: 700, color: 'var(--ink-900)' }}>{ag.name}</span>
              <button
                onClick={() => setOpenSwitch(true)}
                style={{
                  display: 'inline-flex', alignItems: 'center', gap: 6, padding: '5px 11px', borderRadius: 9,
                  border: '1px solid var(--line-2)', background: '#fff', cursor: 'pointer',
                  fontSize: 12.5, fontWeight: 500, color: 'var(--ink-700)',
                }}
                onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--hover)')}
                onMouseLeave={(e) => (e.currentTarget.style.background = '#fff')}
              >
                <Icon.Switch size={14} style={{ color: 'var(--ink-500)' }} />
                切换 Agent
              </button>
            </div>
            <div style={{ fontSize: 13.5, color: 'var(--ink-500)', marginTop: 6, lineHeight: 1.6 }}>
              {ag.desc || ag.tagline}
            </div>
          </div>
        </div>

        {/* composer（用 ncb-fade 仅淡入；不可用 ncb-pop——其 transform 动画(fill:both)会
            令该容器成为 fixed 浮层的包含块，导致技能/权限/模型面板定位偏移） */}
        <div className="ncb-fade">{composer}</div>

        {/* 快捷入口 — 固定三个（技能创建 / 数据分析 / 运维支撑） */}
        {showQuick && (
          <div style={{ marginTop: 22 }}>
            <div style={{ display: 'flex', alignItems: 'center', marginBottom: 11, paddingLeft: 2 }}>
              <span style={{ flex: 1, fontSize: 12.5, fontWeight: 600, color: 'var(--ink-500)' }}>选一个任务，快速开始</span>
              <button
                onClick={() => setShowQuick(false)}
                title="收起"
                style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', cursor: 'pointer', display: 'flex', padding: 4, borderRadius: 6 }}
              >
                <Icon.Close size={15} />
              </button>
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0,1fr))', gap: 10 }}>
              {QUICK_STARTS.map((q) => (
                <button
                  key={q.title}
                  onClick={() => onQuickPrompt(q.prompt)}
                  style={{
                    display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 8,
                    padding: '13px 15px', border: '1px solid var(--line-2)', borderRadius: 12,
                    background: '#fff', cursor: 'pointer', textAlign: 'left', transition: 'all .14s', minWidth: 0,
                  }}
                  onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--hover)'; e.currentTarget.style.borderColor = 'var(--ink-300)' }}
                  onMouseLeave={(e) => { e.currentTarget.style.background = '#fff'; e.currentTarget.style.borderColor = 'var(--line-2)' }}
                >
                  <span style={{ display: 'flex', alignItems: 'center', gap: 7, minWidth: 0, maxWidth: '100%' }}>
                    <Icon.NewMsg size={14} style={{ color: 'var(--ink-400)', flex: 'none' }} />
                    <Avatar agent={ag} size={18} radius={6} />
                    <span style={{ fontSize: 11.5, color: 'var(--ink-500)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                      {ag.name}
                    </span>
                  </span>
                  <span style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink-900)' }}>{q.title}</span>
                  <span style={{ fontSize: 12, color: 'var(--ink-500)', lineHeight: 1.5, display: '-webkit-box', WebkitLineClamp: 3, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>{q.prompt}</span>
                </button>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* 切换 Agent 弹窗 */}
      <Modal open={openSwitch} onClose={closeSwitch} width={440}>
        <div style={{ padding: '20px 22px 8px', display: 'flex', alignItems: 'flex-start', gap: 12 }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 18, fontWeight: 700, color: 'var(--ink-900)' }}>新任务</div>
            <div style={{ fontSize: 13, color: 'var(--ink-500)', marginTop: 4 }}>
              选择一个智能体开始对话。已有的任务将直接打开。
            </div>
          </div>
          <button onClick={closeSwitch} style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', cursor: 'pointer', display: 'flex', padding: 6, borderRadius: 8, flex: 'none' }}>
            <Icon.Close size={18} />
          </button>
        </div>
        {/* 过滤查询：按名称 / 简介 / 标语搜索 */}
        <div style={{ padding: '4px 22px 10px' }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              height: 36,
              padding: '0 12px',
              borderRadius: 10,
              border: '1px solid var(--line-2)',
              background: 'var(--rail)',
              transition: 'border-color .12s',
            }}
          >
            <Icon.Search size={15} style={{ color: 'var(--ink-400)', flex: 'none' }} />
            <input
              value={switchQuery}
              onChange={(e) => setSwitchQuery(e.target.value)}
              placeholder="搜索智能体名称、简介"
              autoFocus
              style={{
                flex: 1,
                minWidth: 0,
                border: 'none',
                outline: 'none',
                background: 'transparent',
                fontSize: 13,
                color: 'var(--ink-900)',
                fontFamily: 'var(--font-sans)',
              }}
            />
            {switchQuery && (
              <button
                onClick={() => setSwitchQuery('')}
                title="清除"
                style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', cursor: 'pointer', display: 'flex', padding: 2, flex: 'none' }}
              >
                <Icon.Close size={13} />
              </button>
            )}
          </div>
        </div>
        <div style={{ maxHeight: 420, overflowY: 'auto', padding: '2px 14px 16px' }}>
          {/* 没有独立的「自动分派」项：通用助手本身就是分派者（已置顶）。留一个
              「不选人」的入口只会造出无身份态，选人后页头再换脸 —— 那正是用户
              抱怨的窗口跳动。 */}
          {filteredAgents.length === 0 && (
            <div style={{ padding: '32px 8px', textAlign: 'center', fontSize: 13, color: 'var(--ink-400)' }}>
              未找到匹配的智能体
            </div>
          )}
          {filteredAgents.map((a) => {
            const active = a.id === agentId
            return (
              <div
                key={a.id}
                onClick={() => { setAgentId(a.id); closeSwitch() }}
                style={{
                  display: 'flex', alignItems: 'flex-start', gap: 13, padding: '12px 12px', borderRadius: 11,
                  cursor: 'pointer', background: active ? 'var(--active)' : 'transparent',
                }}
                onMouseEnter={(e) => { if (!active) e.currentTarget.style.background = 'var(--hover)' }}
                onMouseLeave={(e) => { if (!active) e.currentTarget.style.background = 'transparent' }}
              >
                <AgentAvatarWithStatus agent={a} size={40} radius={12} />
                <span style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 }}>
                    <span style={{ fontSize: 15, fontWeight: 700, color: 'var(--ink-900)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {a.name}
                    </span>
                    <AgentStatusBadge status={a.availability} />
                  </div>
                  <div style={{ fontSize: 12.5, color: 'var(--ink-500)', lineHeight: 1.55, marginTop: 2, display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>
                    {a.desc || a.tagline}
                  </div>
                </span>
                {active && <Icon.Check size={17} style={{ color: 'var(--ink-900)', flex: 'none', marginTop: 2 }} />}
              </div>
            )
          })}
        </div>
      </Modal>
    </div>
  )
}

/* ════════════════════════════════════════════════════════
   智能体列表
   ════════════════════════════════════════════════════════ */
/** 列表页归属筛选：全部 / 我的（自己创建的） / 公共（平台内置的）。 */
type AgentScope = 'all' | 'mine' | 'public'

export function AgentsView({
  onOpenChat,
  onCreateTeam,
  onEditAgent,
  onNewAgent,
  onImport,
  onExport,
  onClone,
  onDelete,
  onRebuild,
}: {
  onOpenChat: (id: string) => void
  onCreateTeam: (id: string) => void
  onEditAgent: (id: string) => void
  onNewAgent: () => void
  onImport: () => void
  onExport: (id: string) => void
  onClone: (id: string) => void
  onDelete: (id: string) => void
  /** 只有管理端会传：镜像发布后往往要一口气刷好几个实例。不传则卡片上不出现该操作。 */
  onRebuild?: (id: string) => void
}) {
  const agents = useAgents()
  const [tab, setTab] = useState<AgentScope>('all')
  const [query, setQuery] = useState('')

  // 归属过滤：我的 = 非内置（自己创建的）；公共 = 平台内置的 10 个智能体
  const mine = agents.filter((a) => !a.isBuiltin)
  const publicAgents = agents.filter((a) => a.isBuiltin === true)
  const scoped = tab === 'mine' ? mine : tab === 'public' ? publicAgents : agents
  const q = query.trim().toLowerCase()
  const visible = q
    ? scoped.filter((a) => [a.name, a.desc, a.tagline].some((s) => (s || '').toLowerCase().includes(q)))
    : scoped
  // 公共页与搜索结果中不放新建入口，避免与当前筛选语义冲突
  const showGhost = tab !== 'public' && !q

  return (
    <div style={{ flex: 1, minWidth: 0, height: '100%', overflowY: 'auto' }}>
      {/* 与知识库 / 定时任务等列表页一致：铺满可用宽度 + 22px 横向留白，不居中也不设宽度上限 */}
      <div style={{ padding: '30px 22px 48px' }}>
        <div style={{ display: 'flex', alignItems: 'flex-end', justifyContent: 'space-between', marginBottom: 18 }}>
          <div>
            <h1 style={{ fontSize: 22, fontWeight: 600, letterSpacing: '-.01em', margin: 0 }}>智能体</h1>
            <p style={{ fontSize: 13.5, color: 'var(--ink-500)', margin: '6px 0 0' }}>
              你的 AI 员工。开启对话，或把多个智能体编入群组协作。
            </p>
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            <Btn variant="ghost" onClick={onImport}>
              <Icon.Upload size={16} />
              导入智能体
            </Btn>
            <Btn variant="primary" onClick={onNewAgent}>
              <Icon.Plus size={16} />
              新建智能体
            </Btn>
          </div>
        </div>

        {/* 归属筛选 + 名称/描述搜索 */}
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 16, flexWrap: 'wrap', marginBottom: 20 }}>
          <div style={{ display: 'inline-flex', gap: 2, background: 'var(--hover)', borderRadius: 10, padding: 3 }}>
            {(
              [
                ['all', '所有', agents.length],
                ['mine', '我的', mine.length],
                ['public', '公共', publicAgents.length],
              ] as [AgentScope, string, number][]
            ).map(([id, label, n]) => (
              <button
                key={id}
                onClick={() => setTab(id)}
                style={{
                  height: 34,
                  padding: '0 16px',
                  border: 'none',
                  borderRadius: 8,
                  cursor: 'pointer',
                  fontSize: 13,
                  fontWeight: 500,
                  whiteSpace: 'nowrap',
                  background: tab === id ? '#fff' : 'transparent',
                  color: tab === id ? 'var(--ink-900)' : 'var(--ink-500)',
                  boxShadow: tab === id ? 'var(--shadow-sm)' : 'none',
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 7,
                }}
              >
                {label}
                <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)' }}>
                  {n}
                </span>
              </button>
            ))}
          </div>

          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              height: 36,
              width: 280,
              maxWidth: '100%',
              padding: '0 12px',
              borderRadius: 10,
              border: '1px solid var(--line-2)',
              background: 'var(--rail)',
            }}
          >
            <Icon.Search size={15} style={{ color: 'var(--ink-400)', flex: 'none' }} />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索名称、描述"
              style={{
                flex: 1,
                minWidth: 0,
                border: 'none',
                outline: 'none',
                background: 'transparent',
                fontSize: 13,
                color: 'var(--ink-900)',
                fontFamily: 'var(--font-sans)',
              }}
            />
            {query && (
              <button
                onClick={() => setQuery('')}
                title="清除"
                style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', cursor: 'pointer', display: 'flex', padding: 2, flex: 'none' }}
              >
                <Icon.Close size={13} />
              </button>
            )}
          </div>
        </div>

        {visible.length === 0 && !showGhost && (
          <div style={{ padding: '56px 8px', textAlign: 'center', fontSize: 13, color: 'var(--ink-400)' }}>
            {q ? '未找到匹配的智能体' : tab === 'public' ? '暂无公共智能体' : '暂无智能体'}
          </div>
        )}

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(296px, 1fr))', gap: 16 }}>
          {/* new agent ghost card — 置于列表首位 */}
          {showGhost && (
            <button
              onClick={onNewAgent}
              style={{
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                justifyContent: 'center',
                gap: 10,
                minHeight: 200,
                border: '1.5px dashed var(--line-2)',
                borderRadius: 16,
                background: 'transparent',
                cursor: 'pointer',
                color: 'var(--ink-500)',
                transition: 'all .15s',
              }}
              onMouseEnter={(e) => {
                e.currentTarget.style.borderColor = 'var(--ink-300)'
                e.currentTarget.style.background = 'var(--rail)'
              }}
              onMouseLeave={(e) => {
                e.currentTarget.style.borderColor = 'var(--line-2)'
                e.currentTarget.style.background = 'transparent'
              }}
            >
              <span
                style={{
                  width: 42,
                  height: 42,
                  borderRadius: 12,
                  border: '1.5px solid var(--line-2)',
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                }}
              >
                <Icon.Plus size={20} />
              </span>
              <span style={{ fontSize: 13.5, fontWeight: 600 }}>新建智能体</span>
            </button>
          )}
          {visible.map((a) => (
            <AgentCard key={a.id} a={a} onOpenChat={onOpenChat} onCreateTeam={onCreateTeam} onEditAgent={onEditAgent} onExport={onExport} onClone={onClone} onDelete={onDelete} onRebuild={onRebuild} />
          ))}
        </div>
      </div>
    </div>
  )
}

function AgentCard({
  a,
  onOpenChat,
  onCreateTeam,
  onEditAgent,
  onExport,
  onClone,
  onDelete,
  onRebuild,
}: {
  a: Agent
  onOpenChat: (id: string) => void
  onCreateTeam: (id: string) => void
  onEditAgent: (id: string) => void
  onExport: (id: string) => void
  onClone: (id: string) => void
  onDelete: (id: string) => void
  onRebuild?: (id: string) => void
}) {
  const [h, setH] = useState(false)
  return (
    <div
      onMouseEnter={() => setH(true)}
      onMouseLeave={() => setH(false)}
      style={{
        border: '1px solid var(--line-2)',
        borderRadius: 16,
        background: '#fff',
        padding: 18,
        display: 'flex',
        flexDirection: 'column',
        boxShadow: h ? 'var(--shadow-md)' : 'var(--shadow-sm)',
        transform: h ? 'translateY(-2px)' : 'none',
        transition: 'all .18s',
      }}
    >
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12, marginBottom: 13 }}>
        <AgentAvatarWithStatus agent={a} size={46} radius={13} />
        <div style={{ flex: 1, minWidth: 0 }}>
          {/* click name → edit panel（共享而来的智能体是只读详情） */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 }}>
            <button
              onClick={() => onEditAgent(a.id)}
              title={a.readOnly ? '查看智能体配置（只读）' : '点击编辑智能体'}
              style={{
                border: 'none',
                background: 'transparent',
                padding: 0,
                cursor: 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
                gap: 6,
                minWidth: 0,
                color: 'var(--ink-900)',
              }}
            >
              <span style={{ fontSize: 15.5, fontWeight: 600, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{a.name}</span>
              {a.readOnly ? (
                <Icon.Globe size={13} style={{ color: 'var(--ink-400)', opacity: h ? 1 : 0, transition: 'opacity .15s', flex: 'none' }} />
              ) : (
                <Icon.Edit size={13} style={{ color: 'var(--ink-400)', opacity: h ? 1 : 0, transition: 'opacity .15s', flex: 'none' }} />
              )}
            </button>
            {/* 状态紧跟名字：卡片上最先被扫到的就是这一行，把「能不能找它干活」摆在这里 */}
            <AgentStatusBadge status={a.availability} />
          </div>
          <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 2 }}>
            {a.tagline}
            {a.readOnly && (
              <span
                style={{
                  marginLeft: 6,
                  fontSize: 11,
                  color: 'var(--ink-500)',
                  background: 'var(--hover)',
                  border: '1px solid var(--line-2)',
                  borderRadius: 6,
                  padding: '1px 6px',
                  whiteSpace: 'nowrap',
                }}
              >
                共享·只读
              </span>
            )}
          </div>
        </div>
        {/* 重新部署只在管理端出现（onRebuild 不传就不渲染），且只读卡片没有权限。 */}
        {onRebuild && !a.readOnly && (
          <button
            onClick={() => onRebuild(a.id)}
            title="重新部署（重新拉取当前版本镜像并重建容器）"
            style={{
              flex: 'none',
              border: 'none',
              background: 'transparent',
              padding: 5,
              borderRadius: 8,
              cursor: 'pointer',
              color: 'var(--ink-400)',
              display: 'inline-flex',
              opacity: h ? 1 : 0,
              transition: 'opacity .15s, color .15s, background .15s',
            }}
            onMouseEnter={(e) => {
              e.currentTarget.style.color = 'var(--ink-900)'
              e.currentTarget.style.background = 'var(--hover)'
            }}
            onMouseLeave={(e) => {
              e.currentTarget.style.color = 'var(--ink-400)'
              e.currentTarget.style.background = 'transparent'
            }}
          >
            <Icon.Refresh size={15} />
          </button>
        )}
        {/* 克隆对所有能看到的智能体开放（含组织内共享而来的只读卡片）：
            副本归克隆者所有，源智能体不受影响。 */}
        <button
          onClick={() => onClone(a.id)}
          title="克隆智能体（含技能与记忆的完整副本）"
          style={{
            flex: 'none',
            border: 'none',
            background: 'transparent',
            padding: 5,
            borderRadius: 8,
            cursor: 'pointer',
            color: 'var(--ink-400)',
            display: 'inline-flex',
            opacity: h ? 1 : 0,
            transition: 'opacity .15s, color .15s, background .15s',
          }}
          onMouseEnter={(e) => {
            e.currentTarget.style.color = 'var(--ink-900)'
            e.currentTarget.style.background = 'var(--hover)'
          }}
          onMouseLeave={(e) => {
            e.currentTarget.style.color = 'var(--ink-400)'
            e.currentTarget.style.background = 'transparent'
          }}
        >
          <Icon.Copy size={15} />
        </button>
        {!a.readOnly && (
          <button
            onClick={() => onDelete(a.id)}
            title="删除智能体"
            style={{
              flex: 'none',
              border: 'none',
              background: 'transparent',
              padding: 5,
              borderRadius: 8,
              cursor: 'pointer',
              color: 'var(--ink-400)',
              display: 'inline-flex',
              opacity: h ? 1 : 0,
              transition: 'opacity .15s, color .15s, background .15s',
            }}
            onMouseEnter={(e) => {
              e.currentTarget.style.color = 'var(--danger)'
              e.currentTarget.style.background = 'rgba(220,80,80,.1)'
            }}
            onMouseLeave={(e) => {
              e.currentTarget.style.color = 'var(--ink-400)'
              e.currentTarget.style.background = 'transparent'
            }}
          >
            <Icon.Trash size={15} />
          </button>
        )}
      </div>
      <p style={{ fontSize: 13, lineHeight: 1.6, color: 'var(--ink-600)', margin: '0 0 14px', flex: 1, textWrap: 'pretty' }}>
        {a.desc || a.tagline}
      </p>
      {a.builtin.length > 0 && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 15 }}>
          {a.builtin.map((b) => (
            <span
              key={b}
              style={{
                fontSize: 11,
                color: 'var(--ink-500)',
                background: 'var(--hover)',
                border: '1px solid var(--line-2)',
                borderRadius: 6,
                padding: '2px 7px',
                whiteSpace: 'nowrap',
                flex: 'none',
              }}
            >
              {b}
            </span>
          ))}
        </div>
      )}
      <div style={{ display: 'flex', gap: 8 }}>
        {/* 不可用时按钮照样能点：历史消息还得看，输入框那一层已经会自己锁上。
            这里只把原因说清楚，别让用户点进去才发现发不出去。 */}
        <Btn
          variant="primary"
          size="sm"
          style={{ flex: 1, justifyContent: 'center' }}
          title={statusMeta(a.availability)?.hint}
          onClick={() => onOpenChat(a.id)}
        >
          <Icon.NewMsg size={15} />
          开始对话
        </Btn>
        {!a.readOnly && (
          <>
            <Btn variant="ghost" size="sm" onClick={() => onCreateTeam(a.id)} title="以该智能体创建群组">
              <Icon.UserPlus size={15} />
              创建群组
            </Btn>
            <Btn variant="ghost" size="sm" onClick={() => onExport(a.id)} title="导出智能体（技能+记忆）">
              <Icon.Download size={15} />
            </Btn>
          </>
        )}
      </div>
    </div>
  )
}

/* ════════════════════════════════════════════════════════
   插件管理 — Skill + MCP（通用技能）
   ════════════════════════════════════════════════════════ */
export function SkillsView() {
  const realSkills = useSkills()
  // 全局技能开关后端无对应（按 session/instance 配置），这里仅本地展示态。
  const [overrides, setOverrides] = useState<Record<string, boolean>>({})
  const toggleSkill = (id: string, cur: boolean) => setOverrides((o) => ({ ...o, [id]: !cur }))

  return (
    <div style={{ flex: 1, minWidth: 0, height: '100%', overflowY: 'auto' }}>
      <div style={{ maxWidth: 920, margin: '0 auto', padding: '30px 32px 48px' }}>
        <h1 style={{ fontSize: 22, fontWeight: 600, letterSpacing: '-.01em', margin: 0 }}>插件</h1>
        <p style={{ fontSize: 13.5, color: 'var(--ink-500)', margin: '6px 0 20px' }}>
          在此配置 <b style={{ color: 'var(--ink-700)' }}>通用技能</b>，开启后对所有智能体（AI
          员工）生效；对话中也可临时勾选。
        </p>

        {realSkills.length === 0 && (
          <div style={{ padding: '48px 8px', textAlign: 'center', fontSize: 13, color: 'var(--ink-400)' }}>
            暂无可用技能。
          </div>
        )}
        {realSkills.length > 0 && (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))', gap: 12 }}>
            {realSkills.map((s) => {
              const G = Icon[s.icon] || Icon.Plugin
              const on = overrides[s.id] ?? s.on
              return (
                <div
                  key={s.id}
                  style={{
                    display: 'flex',
                    alignItems: 'flex-start',
                    gap: 12,
                    padding: 15,
                    border: '1px solid var(--line-2)',
                    borderRadius: 13,
                    background: '#fff',
                  }}
                >
                  <span
                    style={{
                      width: 38,
                      height: 38,
                      borderRadius: 11,
                      background: 'var(--hover)',
                      color: 'var(--ink-700)',
                      display: 'inline-flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      flex: 'none',
                    }}
                  >
                    <G size={19} />
                  </span>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontSize: 14, fontWeight: 600 }}>{s.name}</div>
                    <div style={{ fontSize: 12, color: 'var(--ink-500)', lineHeight: 1.5, marginTop: 3 }}>{s.desc}</div>
                  </div>
                  <Toggle on={on} onClick={() => toggleSkill(s.id, on)} />
                </div>
              )
            })}
          </div>
        )}

        <div style={{ marginTop: 24, padding: '16px 18px', border: '1px solid var(--line-2)', borderRadius: 13, background: 'var(--rail)' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, fontSize: 13, fontWeight: 600, color: 'var(--ink-700)' }}>
            <Icon.Plugin size={16} />
            MCP 服务
          </div>
          <div style={{ fontSize: 12.5, color: 'var(--ink-500)', marginTop: 6, lineHeight: 1.6 }}>
            MCP（Model Context Protocol）服务按智能体单独配置。请在「智能体」中选择目标员工，进入编辑面板的「MCP」标签页管理。
          </div>
        </div>
      </div>
    </div>
  )
}

function Toggle({ on, onClick }: { on: boolean; onClick: () => void }) {
  return (
    <button
      onClick={onClick}
      style={{
        width: 40,
        height: 23,
        borderRadius: 12,
        border: 'none',
        cursor: 'pointer',
        flex: 'none',
        background: on ? 'var(--accent)' : 'var(--line-2)',
        position: 'relative',
        transition: 'background .18s',
        padding: 0,
      }}
    >
      <span
        style={{
          position: 'absolute',
          top: 2.5,
          left: on ? 20 : 2.5,
          width: 18,
          height: 18,
          borderRadius: '50%',
          background: '#fff',
          boxShadow: '0 1px 3px rgba(0,0,0,.25)',
          transition: 'left .18s',
        }}
      />
    </button>
  )
}

/* ════════════════════════════════════════════════════════
   渠道 — 占位
   ════════════════════════════════════════════════════════ */
export function ChannelsView() {
  return (
    <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100%' }}>
      <div style={{ textAlign: 'center', color: 'var(--ink-400)' }}>
        <span
          style={{
            width: 56,
            height: 56,
            borderRadius: 16,
            background: 'var(--hover)',
            color: 'var(--ink-400)',
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            marginBottom: 14,
          }}
        >
          <Icon.Channel size={26} />
        </span>
        <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink-600)' }}>消息渠道</div>
        <div style={{ fontSize: 13, marginTop: 6 }}>
          接入飞书、企业微信、Slack 等，让智能体在你的工作渠道中待命。
        </div>
      </div>
    </div>
  )
}
