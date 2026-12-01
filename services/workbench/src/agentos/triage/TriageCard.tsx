// TriageCard.tsx — 分诊过程卡：候选员工、决策理由、组队确认、失败退回手选。
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { CandidateRow, asCandidate } from '../agentCandidate'
import { Icon } from '../icons'
import { Badge, Btn } from '../primitives'
import type { Agent } from '../data'
import { GROUP_MEMBER_MAX } from './constants'
import type { TriagePhase, TriageState } from './useTriage'

const PHASE_TEXT: Record<TriagePhase, string> = {
  idle: '',
  recalling: '正在筛选能解决这个问题的 AI 员工…',
  deciding: '正在判断由谁来做…',
  confirming: '',
  ready: '已就绪',
  failed: '',
}

export function TriageCard({
  state,
  agents,
  onConfirm,
  onReject,
  onPick,
  onRetry,
  onCreateAgent,
}: {
  state: TriageState
  agents: Agent[]
  onConfirm: (agentIds: string[], coordinatorId: string | null) => void
  onReject: () => void
  /** 点选单个员工直接开聊（失败降级路径），首条消息由调用方发出。 */
  onPick: (instanceId: string) => void
  onRetry: () => void
  onCreateAgent: () => void
}) {
  const { phase, decision, candidates, error } = state
  const { t } = useTranslation()
  const [picked, setPicked] = useState<string[]>([])
  const [coordinator, setCoordinator] = useState<string | null>(null)

  // 决策变化时重置选择：用户在上一轮的勾选对新决策没有意义
  useEffect(() => {
    setPicked(decision?.chosen_ids ?? [])
    setCoordinator(decision?.coordinator_id ?? null)
  }, [decision?.id])

  if (phase === 'idle') return null

  const toggle = (id: string) => {
    setPicked((prev) => {
      if (prev.includes(id)) {
        const next = prev.filter((x) => x !== id)
        if (coordinator === id) setCoordinator(next[0] ?? null)
        return next
      }
      if (prev.length >= GROUP_MEMBER_MAX) return prev
      return [...prev, id]
    })
  }

  const box = {
    border: '1px solid var(--line-2)', borderRadius: 12, background: '#fff',
    padding: '14px 16px', marginTop: 14,
  } as const

  if (phase === 'recalling' || phase === 'deciding') {
    return (
      <div style={box}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 9 }}>
          <Icon.Sparkle size={15} style={{ color: 'var(--ink-500)' }} />
          <span style={{ fontSize: 13, color: 'var(--ink-700)' }}>{PHASE_TEXT[phase]}</span>
        </div>
        {candidates.length > 0 && (
          <div style={{ marginTop: 11, display: 'flex', flexDirection: 'column', gap: 7 }}>
            {candidates.slice(0, 3).map((c) => (
              <CandidateRow
                key={c.instance_id}
                candidate={c}
                agents={agents}
                selected={false}
                isCoordinator={false}
              />
            ))}
          </div>
        )}
      </div>
    )
  }

  if (phase === 'failed') {
    // 降级三级：分诊召回的候选 → 本地已有员工 → 一个都没有
    const fallback = candidates.length
      ? candidates
      : agents.slice(0, 4).map(asCandidate)
    return (
      <div style={box}>
        <div style={{ display: 'flex', alignItems: 'flex-start', gap: 9 }}>
          <Icon.Shield size={15} style={{ color: 'var(--warn, #d8861f)', marginTop: 2, flex: 'none' }} />
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 13, color: 'var(--ink-700)', lineHeight: 1.55 }}>
              {error || '智能分派暂时不可用，请稍后重试'}
            </div>
            {state.objective && (
              <div
                style={{
                  fontSize: 12, color: 'var(--ink-400)', marginTop: 4,
                  display: '-webkit-box', WebkitLineClamp: 2,
                  WebkitBoxOrient: 'vertical', overflow: 'hidden',
                }}
              >
                你的问题：{state.objective}
              </div>
            )}
          </div>
        </div>

        {fallback.length > 0 ? (
          <>
            <div
              style={{
                fontSize: 11.5, color: 'var(--ink-400)', margin: '12px 0 7px',
              }}
            >
              点一位员工，直接把这个问题交给 TA
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 7 }}>
              {fallback.map((c) => (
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
          {fallback.length === 0 && (
            <Btn size="sm" onClick={onCreateAgent}>去创建 AI 员工</Btn>
          )}
          <Btn size="sm" onClick={onReject}>重新描述</Btn>
          <Btn size="sm" variant="primary" onClick={onRetry}>重试</Btn>
        </div>
      </div>
    )
  }

  if (phase === 'ready') {
    return (
      <div style={box}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 9 }}>
          <Icon.Check size={15} style={{ color: 'var(--ok)' }} />
          <span style={{ fontSize: 13, color: 'var(--ink-700)' }}>
            {decision?.reason || '已安排好由谁来处理'}
          </span>
        </div>
      </div>
    )
  }

  // confirming：需要用户确认（组队，或置信度不足的单选）
  const isGroup = decision?.decision === 'group'
  const pool = candidates

  // 一个候选都没有说明组织里没有可对话的员工，给出口而不是一张空卡
  if (pool.length === 0) {
    return (
      <div style={box}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 9 }}>
          <Icon.Sparkle size={15} style={{ color: 'var(--ink-500)', flex: 'none' }} />
          <span style={{ flex: 1, fontSize: 13, color: 'var(--ink-700)' }}>
            {decision?.reason || '当前没有可对话的 AI 员工，先创建一位再试'}
          </span>
          <Btn size="sm" variant="primary" onClick={onCreateAgent}>去创建 AI 员工</Btn>
        </div>
      </div>
    )
  }

  return (
    <div style={box}>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 9, marginBottom: 11 }}>
        <Icon.Sparkle size={15} style={{ color: 'var(--ink-500)', marginTop: 2, flex: 'none' }} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>
            {isGroup
              ? `建议组建「${decision?.group_name || '协作小组'}」协作完成`
              : '请确认由谁来处理'}
          </div>
          {decision?.reason && (
            <div style={{ fontSize: 12.5, color: 'var(--ink-500)', marginTop: 4, lineHeight: 1.55 }}>
              {decision.reason}
            </div>
          )}
        </div>
        {!decision?.llm_used && <Badge>关键词匹配</Badge>}
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: 7 }}>
        {pool.map((c) => (
          <CandidateRow
            key={c.instance_id}
            candidate={c}
            agents={agents}
            selected={picked.includes(c.instance_id)}
            isCoordinator={picked.length > 1 && coordinator === c.instance_id}
            onToggle={() => toggle(c.instance_id)}
            onSetCoordinator={picked.length > 1 ? () => setCoordinator(c.instance_id) : undefined}
          />
        ))}
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 9, marginTop: 13 }}>
        <span style={{ flex: 1, fontSize: 11.5, color: 'var(--ink-400)' }}>
          {picked.length > 1
            ? t('triage.groupPreview', { count: picked.length, max: GROUP_MEMBER_MAX })
            : '将直接与该员工开始对话'}
        </span>
        <Btn size="sm" onClick={onReject}>手动选择</Btn>
        <Btn
          size="sm"
          variant="primary"
          disabled={picked.length === 0}
          onClick={() => onConfirm(picked, picked.length > 1 ? coordinator : null)}
        >
          {picked.length > 1 ? '组建并开始' : '开始对话'}
        </Btn>
      </div>
    </div>
  )
}
