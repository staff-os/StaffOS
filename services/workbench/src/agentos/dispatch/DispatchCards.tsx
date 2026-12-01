// DispatchCards.tsx — 全局调度在单聊里的几张卡：建群方案、建群成功、执行中、失败兜底。
//
// 与 TriageCard 的差别在于确认后会发生什么：triage 的确认会新建工作区，
// 所以要选负责人；调度这边群是平台建好的，卡上给的是方案与出口。
import { useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { CandidateRow, asCandidate } from '../agentCandidate'
import { Icon } from '../icons'
import { Avatar, Badge, Btn } from '../primitives'
import type { Agent } from '../data'
import type {
  DispatchGroupMember,
  DispatchGroupPlan,
} from '@/agentos/dispatch/dispatchApi'
import type {
  DispatchAssignment,
  DispatchFallback,
  DispatchGate,
} from '@/store/workbench'

const box = {
  border: '1px solid var(--line-2)', borderRadius: 12, background: '#fff',
  padding: '14px 16px', marginTop: 14,
} as const

/**
 * 建群方案卡的倒计时秒数（已决策 §7-6）。
 *
 * 常量化是为了按数据回调：30s 够读完一份三行的方案，又不至于让人以为系统卡住。
 */
export const GROUP_PLAN_COUNTDOWN_S = 30

/**
 * 任务原文。卡片弹出来时会话里那条消息可能已经被顶出视口，用户对着「请确认由谁
 * 来做」却看不到自己刚说了什么 —— 这是「输入内容丢了」的观感来源之一。
 */
function Objective({ text }: { text: string }) {
  if (!text) return null
  return (
    <div
      style={{
        fontSize: 12.5, color: 'var(--ink-600)', lineHeight: 1.55,
        background: 'var(--rail)', border: '1px solid var(--line-2)',
        borderRadius: 9, padding: '8px 11px', marginBottom: 11,
        display: '-webkit-box', WebkitLineClamp: 3,
        WebkitBoxOrient: 'vertical', overflow: 'hidden',
      }}
    >
      {text}
    </div>
  )
}

/**
 * 存量 run 的降级方案：`awaiting_confirm` 停在改造之前，`group_plan` 是空的。
 * 用决策里现成的字段拼一份出来，免得老 run 刷新回来对着一张空卡。
 */
function planOf(gate: DispatchGate): DispatchGroupPlan {
  if (gate.groupPlan) return gate.groupPlan
  const chosen = gate.candidates.filter((c) => gate.chosenIds.includes(c.instance_id))
  return {
    group_name: gate.objective.slice(0, 48) || '协作群聊',
    goal: gate.objective,
    members: chosen.map((c) => ({
      instance_id: c.instance_id,
      name: c.name,
      role: c.summary || c.description || '',
      online: c.online,
    })),
    coordinator_id: gate.coordinatorId,
    context: { messages: 0, attachments: 0 },
  }
}

/** 方案里的一行：谁 + 负责什么。职责为空时退回名字，不留半行空白。 */
function MemberLine({ member, agents }: { member: DispatchGroupMember; agents: Agent[] }) {
  const ag = agents.find((a) => a.id === member.instance_id)
  return (
    <div style={{ display: 'flex', alignItems: 'flex-start', gap: 8, minWidth: 0 }}>
      {ag ? <Avatar agent={ag} size={22} radius={7} /> : <Icon.Agent size={22} />}
      <div style={{ flex: 1, minWidth: 0, fontSize: 12.5, lineHeight: 1.55 }}>
        <span style={{ fontWeight: 600, color: 'var(--ink-900)' }}>{member.name}</span>
        {member.role && <span style={{ color: 'var(--ink-500)' }}> — {member.role}</span>}
        {!member.online && <span style={{ marginLeft: 6 }}><Badge>离线</Badge></span>}
      </div>
    </div>
  )
}

/** 三选项里的一行。原生 radio 支持键盘操作，聚焦时倒计时会被外层暂停。 */
function PlanChoice({
  checked, label, hint, onPick, children,
}: {
  checked: boolean
  label: string
  hint?: string
  onPick: () => void
  children?: ReactNode
}) {
  return (
    <label
      style={{
        display: 'block', padding: '8px 10px', borderRadius: 9, cursor: 'pointer',
        border: `1px solid ${checked ? 'var(--ink-300)' : 'var(--line-2)'}`,
        background: checked ? 'var(--hover)' : '#fff',
      }}
    >
      <span style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <input
          type="radio"
          checked={checked}
          onChange={onPick}
          style={{ accentColor: 'var(--accent)', flex: 'none' }}
        />
        <span style={{ fontSize: 12.5, color: 'var(--ink-800)' }}>{label}</span>
        {hint && <span style={{ fontSize: 11, color: 'var(--ink-400)' }}>{hint}</span>}
      </span>
      {children}
    </label>
  )
}

/**
 * 建群方案卡：平台已经把群怎么建定好了，这张卡是让用户**有机会否决**。
 *
 * **它不是已废除的确认门。** 那张卡上是一堆候选、不勾就卡死；这张卡上是一份成型
 * 的方案，用户什么都不做也会在 {@link GROUP_PLAN_COUNTDOWN_S} 秒后自动前进。改这里
 * 之前先读 docs/任务交互流程整理-通用助手与群聊升级.md §4.3 的对照表 —— 把「必须
 * 选」加回来就是回退。
 *
 * 倒计时只在卡片完整进入视口后开始（用户没看见的东西不该替他跑表），悬停或聚焦
 * 即暂停，选了「先不建群」之后彻底停（自动前进的语义正是「建群」，跟他刚表达的
 * 意思相反）。
 */
export function DispatchGateCard({
  gate,
  agents,
  onConfirm,
  onReject,
  onCreateAgent,
}: {
  gate: DispatchGate
  agents: Agent[]
  onConfirm: (agentIds: string[], note: string) => void
  onReject: () => void
  onCreateAgent: () => void
}) {
  const plan = useMemo(() => planOf(gate), [gate])
  const [choice, setChoice] = useState<'create' | 'self' | 'note'>('create')
  const [note, setNote] = useState('')
  const [left, setLeft] = useState(GROUP_PLAN_COUNTDOWN_S)
  const [seen, setSeen] = useState(false)
  const [held, setHeld] = useState(false)
  const cardRef = useRef<HTMLDivElement>(null)
  const firedRef = useRef(false)

  // 换了一轮决策就重置：上一轮的选择与秒数对新方案没有意义
  useEffect(() => {
    setChoice('create')
    setNote('')
    setLeft(GROUP_PLAN_COUNTDOWN_S)
    setSeen(false)
    firedRef.current = false
  }, [gate.runId])

  // 完整进入视口才认作「用户看见了」。没有 IntersectionObserver（jsdom、老浏览器）
  // 时直接认，宁可早计时也不能让卡永远停在那儿。
  useEffect(() => {
    const el = cardRef.current
    if (!el || typeof IntersectionObserver === 'undefined') {
      setSeen(true)
      return
    }
    const ob = new IntersectionObserver(
      (entries) => entries.forEach((e) => e.isIntersecting && setSeen(true)),
      { threshold: 1 },
    )
    ob.observe(el)
    return () => ob.disconnect()
  }, [gate.runId])

  const ticking = seen && !held && choice === 'create' && gate.candidates.length > 0
  useEffect(() => {
    if (!ticking) return
    const t = setInterval(() => setLeft((n) => Math.max(0, n - 1)), 1000)
    return () => clearInterval(t)
  }, [ticking])

  const memberIds = plan.members.map((m) => m.instance_id)
  const submit = (pick: 'create' | 'self' | 'note') => {
    if (firedRef.current) return
    firedRef.current = true
    if (pick === 'self') onReject()
    else onConfirm(memberIds, pick === 'note' ? note.trim() : '')
  }

  useEffect(() => {
    if (left === 0 && ticking) submit('create')
  }, [left, ticking])

  // 一个候选都没有说明组织里没有可对话的员工，给出口而不是一张空卡
  if (gate.candidates.length === 0) {
    return (
      <div style={box}>
        <Objective text={gate.objective} />
        <div style={{ display: 'flex', alignItems: 'center', gap: 9 }}>
          <Icon.Sparkle size={15} style={{ color: 'var(--ink-500)', flex: 'none' }} />
          <span style={{ flex: 1, fontSize: 13, color: 'var(--ink-700)' }}>
            {gate.reason || '当前没有可对话的 AI 员工，先创建一位再试'}
          </span>
          <Btn size="sm" variant="primary" onClick={onCreateAgent}>去创建 AI 员工</Btn>
        </div>
      </div>
    )
  }

  const ctx = plan.context || { messages: 0, attachments: 0 }
  const sync = [
    ctx.messages > 0 ? `本次对话 ${ctx.messages} 条上下文` : '',
    ctx.attachments > 0 ? `${ctx.attachments} 个附件` : '',
  ].filter(Boolean).join('、')

  return (
    <div
      ref={cardRef}
      onMouseEnter={() => setHeld(true)}
      onMouseLeave={() => setHeld(false)}
      onFocusCapture={() => setHeld(true)}
      onBlurCapture={() => setHeld(false)}
      style={box}
    >
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 9, marginBottom: 11 }}>
        <Icon.Team size={15} style={{ color: 'var(--ink-500)', marginTop: 2, flex: 'none' }} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>建群方案</div>
          {gate.reason && (
            <div style={{ fontSize: 12.5, color: 'var(--ink-500)', marginTop: 4, lineHeight: 1.55 }}>
              {gate.reason}
            </div>
          )}
        </div>
        {plan.members.length > 1 && <Badge tone="info">多人协作</Badge>}
      </div>

      <div
        style={{
          background: 'var(--rail)', border: '1px solid var(--line-2)', borderRadius: 9,
          padding: '10px 12px', display: 'flex', flexDirection: 'column', gap: 8,
        }}
      >
        <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-900)' }}>
          {plan.group_name}
        </div>
        {plan.goal && (
          <div
            style={{
              fontSize: 12.5, color: 'var(--ink-600)', lineHeight: 1.55,
              display: '-webkit-box', WebkitLineClamp: 3,
              WebkitBoxOrient: 'vertical', overflow: 'hidden',
            }}
          >
            群聊目标：{plan.goal}
          </div>
        )}
        {plan.members.length > 0 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 7 }}>
            {plan.members.map((m) => (
              <MemberLine key={m.instance_id} member={m} agents={agents} />
            ))}
          </div>
        )}
        {sync && (
          <div style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>将同步：{sync}</div>
        )}
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 11 }}>
        <PlanChoice
          checked={choice === 'create'}
          label="建群并开始"
          hint="默认"
          onPick={() => setChoice('create')}
        />
        <PlanChoice
          checked={choice === 'self'}
          label="先不建群，你继续帮我理一理"
          onPick={() => setChoice('self')}
        />
        <PlanChoice
          checked={choice === 'note'}
          label="补充说明…"
          onPick={() => setChoice('note')}
        >
          {choice === 'note' && (
            <textarea
              value={note}
              autoFocus
              onChange={(e) => setNote(e.target.value)}
              onClick={(e) => e.preventDefault()}
              placeholder="要让大家知道的补充信息，会并入发到群里的第一条消息"
              rows={2}
              style={{
                width: '100%', marginTop: 8, resize: 'vertical', boxSizing: 'border-box',
                border: '1px solid var(--line-2)', borderRadius: 8, padding: '7px 9px',
                fontSize: 12.5, lineHeight: 1.55, color: 'var(--ink-800)',
                fontFamily: 'inherit', outline: 'none',
              }}
            />
          )}
        </PlanChoice>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 9, marginTop: 13 }}>
        <span style={{ flex: 1, fontSize: 11.5, color: 'var(--ink-400)' }}>
          {choice === 'self'
            ? '不建群，助手在这条单聊里继续陪你把事情理清楚'
            : held
              ? '倒计时已暂停'
              : `${left}s 后自动建群并开始`}
        </span>
        <Btn size="sm" onClick={() => submit('create')}>跳过</Btn>
        <Btn size="sm" variant="primary" onClick={() => submit(choice)}>确认</Btn>
      </div>
    </div>
  )
}

/**
 * 执行中：谁在做、为什么是他，外加一个「换人」出口。
 *
 * 达到置信度就直接开干，不要求用户先点头 —— 但纠错权得一直在手边，否则「不用选」
 * 就变成了「没得选」。谁在做这件事本身在对话流里已有交接行（HandoffLine），
 * 这张卡的存在意义是那个常驻的出口。
 */
export function DispatchAssignmentCard({
  assignment,
  onReassign,
}: {
  assignment: DispatchAssignment
  onReassign: () => void
}) {
  const names = assignment.candidates
    .filter((c) => assignment.chosenIds.includes(c.instance_id))
    .map((c) => c.name)
  const who = names.length > 0 ? names.join('、') : `${assignment.chosenIds.length} 位员工`

  return (
    <div style={{ ...box, display: 'flex', alignItems: 'flex-start', gap: 9 }}>
      <Icon.Sparkle size={15} style={{ color: 'var(--ink-500)', marginTop: 2, flex: 'none' }} />
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: 13, color: 'var(--ink-700)' }}>
          已交给 <b style={{ color: 'var(--ink-900)' }}>{who}</b>
          {names.length > 1 && ' 协作处理'}
        </div>
        {assignment.reason && (
          <div
            style={{
              fontSize: 12, color: 'var(--ink-500)', marginTop: 3, lineHeight: 1.5,
              display: '-webkit-box', WebkitLineClamp: 2,
              WebkitBoxOrient: 'vertical', overflow: 'hidden',
            }}
          >
            {assignment.reason}
          </div>
        )}
      </div>
      <Btn size="sm" onClick={onReassign}>换人</Btn>
    </div>
  )
}

/** 失败兜底：候选还在就让用户一键点选，别把他丢回员工列表自己翻。 */
export function DispatchFallbackCard({
  fallback,
  agents,
  onPick,
  onRetry,
  onDismiss,
  onCreateAgent,
}: {
  fallback: DispatchFallback
  agents: Agent[]
  /** 点选一位员工，直接把原目标交给 TA（转为普通单聊）。 */
  onPick: (instanceId: string) => void
  onRetry: () => void
  onDismiss: () => void
  onCreateAgent: () => void
}) {
  // 降级三级：调度召回的候选 → 本地已有员工 → 一个都没有
  const pool = fallback.candidates.length
    ? fallback.candidates
    : agents.slice(0, 4).map(asCandidate)

  return (
    <div style={box}>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 9 }}>
        <Icon.Shield size={15} style={{ color: 'var(--warn, #d8861f)', marginTop: 2, flex: 'none' }} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 13, color: 'var(--ink-700)', lineHeight: 1.55 }}>
            {fallback.message}
          </div>
          {fallback.objective && (
            <div
              style={{
                fontSize: 12, color: 'var(--ink-400)', marginTop: 4,
                display: '-webkit-box', WebkitLineClamp: 2,
                WebkitBoxOrient: 'vertical', overflow: 'hidden',
              }}
            >
              你的任务：{fallback.objective}
            </div>
          )}
        </div>
      </div>

      {pool.length > 0 ? (
        <>
          <div style={{ fontSize: 11.5, color: 'var(--ink-400)', margin: '12px 0 7px' }}>
            点一位员工，直接把这件事交给 TA
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 7 }}>
            {pool.map((c) => (
              <CandidateRow
                key={c.instance_id}
                candidate={c}
                agents={agents}
                selected={false}
                isCoordinator={false}
                onToggle={() => onPick(c.instance_id)}
              />
            ))}
          </div>
        </>
      ) : (
        <div style={{ fontSize: 12.5, color: 'var(--ink-500)', marginTop: 11 }}>
          当前组织还没有可对话的 AI 员工，先创建一位再试。
        </div>
      )}

      <div style={{ display: 'flex', alignItems: 'center', gap: 9, marginTop: 13 }}>
        <span style={{ flex: 1 }} />
        {pool.length === 0 && (
          <Btn size="sm" onClick={onCreateAgent}>去创建 AI 员工</Btn>
        )}
        <Btn size="sm" onClick={onDismiss}>知道了</Btn>
        <Btn size="sm" variant="primary" onClick={onRetry}>重试</Btn>
      </div>
    </div>
  )
}
