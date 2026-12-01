// chat.askQuestion.tsx — AskUserQuestion 的交互表单。
//
// 这类工具调用本质是「智能体在问用户」，不是「一次要放行的危险操作」。走审批通道
// 只是因为它同样要阻塞等人回应；把它渲染成仅此一次 / 始终允许 / 拒绝三个按钮，
// 用户根本没有回答问题的入口——「始终允许」对一个提问更是无从谈起。
//
// 表单提交 = 放行 + 把作答交回引擎：答案随 `updatedInput` 回到 CLI 的工具结果里
// （链路见 bridges/dataagent/src/approvalResponse.ts）。
//
// 入参归一逻辑对齐 DataAgent 桌面端 `desktop/src/components/chat/AskUserQuestion.tsx`
// 的 parseInput / normalizeQuestion —— 同一个工具的入参可能是几种形状，两端要认得
// 一样多，否则平台这边会把桌面端能渲染的问题判成「没有问题」。跨仓无法 import，照抄。

import { useMemo, useState } from 'react'
import { Icon } from './icons'
import { Btn } from './primitives'
import type { ApprovalRequest } from '@/store/agentRun'
import { useWorkbenchStore } from '@/store/workbench'

export const ASK_USER_QUESTION_TOOL = 'AskUserQuestion'

export type QuestionOption = {
  label: string
  description?: string
}

export type Question = {
  question: string
  header?: string
  options?: QuestionOption[]
  multiSelect?: boolean
  responseType?: 'choice' | 'text'
  placeholder?: string
}

/** `questions` 可能是已解析的数组，也可能还是一层 JSON 字符串。 */
function normalizeInput(input: unknown): Record<string, unknown> {
  if (!input || typeof input !== 'object' || Array.isArray(input)) return {}
  const obj = input as Record<string, unknown>
  if (typeof obj.questions === 'string') {
    try {
      const questions = JSON.parse(obj.questions) as unknown
      if (Array.isArray(questions)) return { ...obj, questions }
    } catch {
      // 解析不了就保持原样：下面会判成「没有问题」，卡片退回普通审批。
    }
  }
  return obj
}

function normalizeQuestion(value: unknown): Question | null {
  if (!value || typeof value !== 'object') return null
  const raw = value as Record<string, unknown>
  if (typeof raw.question !== 'string' || !raw.question.trim()) return null

  const options = Array.isArray(raw.options)
    ? raw.options
        .filter((o): o is Record<string, unknown> => Boolean(o) && typeof o === 'object')
        .filter((o) => typeof o.label === 'string' && o.label.trim().length > 0)
        .map((o) => ({
          label: o.label as string,
          ...(typeof o.description === 'string' ? { description: o.description } : {}),
        }))
    : undefined

  return {
    question: raw.question,
    ...(typeof raw.header === 'string' ? { header: raw.header } : {}),
    ...(options ? { options } : {}),
    ...(typeof raw.multiSelect === 'boolean' ? { multiSelect: raw.multiSelect } : {}),
    ...(raw.responseType === 'choice' || raw.responseType === 'text'
      ? { responseType: raw.responseType }
      : {}),
    ...(typeof raw.placeholder === 'string' ? { placeholder: raw.placeholder } : {}),
  }
}

/** 从审批入参里解析出问题列表；不是提问、或形状不认识时返回空数组。 */
export function parseQuestions(input: unknown): Question[] {
  const obj = normalizeInput(input)
  if (Array.isArray(obj.questions)) {
    return obj.questions
      .map(normalizeQuestion)
      .filter((q): q is Question => q !== null)
  }
  // 单问题形状：{ question, options }
  if (typeof obj.question === 'string') {
    const single = normalizeQuestion(obj)
    return single ? [single] : []
  }
  return []
}

/**
 * 这张审批卡片能不能渲染成问答表单。
 *
 * 必须同时满足工具名与「解析得出问题」：`params` 只在结构化入参没超体积上限时才会
 * 下发，拿不到就老老实实退回普通审批卡片，而不是显示一张空表单。
 */
export function askQuestionsOf(ap: ApprovalRequest): Question[] {
  if (ap.tool_name !== ASK_USER_QUESTION_TOOL) return []
  return parseQuestions(ap.params)
}

type Selections = Record<number, string[]>
type FreeTexts = Record<number, string>

function selectedAnswer(question: Question, selected: string[] | undefined): string {
  if (!selected || selected.length === 0) return ''
  return question.multiSelect ? selected.join('、') : selected[0] ?? ''
}

export function AskQuestionForm({
  runId,
  ap,
  questions,
}: {
  runId: string
  ap: ApprovalRequest
  questions: Question[]
}) {
  const submitApproval = useWorkbenchStore((s) => s.submitApproval)
  const [tab, setTab] = useState(0)
  const [selections, setSelections] = useState<Selections>({})
  const [freeTexts, setFreeTexts] = useState<FreeTexts>({})
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)

  const resolved = ap.status !== 'pending'
  const activeIndex = Math.min(tab, questions.length - 1)
  const active = questions[activeIndex]

  // 已决的卡片显示当时的作答。answers 由引擎随结论回帧带回并落进事件，
  // 所以刷新页面后仍在。
  const answered = useMemo(
    () => questions
      .map((q) => [q.header || q.question, ap.answers?.[q.question]] as const)
      .filter((pair): pair is readonly [string, string] => Boolean(pair[1])),
    [ap.answers, questions],
  )

  if (!active) return null

  const pick = (label: string) => {
    if (resolved) return
    setSelections((prev) => {
      const selected = prev[activeIndex] ?? []
      if (active.multiSelect) {
        const next = selected.includes(label)
          ? selected.filter((v) => v !== label)
          : [...selected, label]
        const copy = { ...prev }
        if (next.length > 0) copy[activeIndex] = next
        else delete copy[activeIndex]
        return copy
      }
      // 单选再点一次取消，避免选错了没法回到「未选」
      if (selected[0] === label) {
        const copy = { ...prev }
        delete copy[activeIndex]
        return copy
      }
      return { ...prev, [activeIndex]: [label] }
    })
    // 选项与自定义回复互斥：两个都填等于两个答案，回给引擎的只能有一个。
    setFreeTexts((prev) => {
      if (!prev[activeIndex]) return prev
      const copy = { ...prev }
      delete copy[activeIndex]
      return copy
    })
  }

  const typeFreeText = (value: string) => {
    if (resolved) return
    setFreeTexts((prev) => {
      const copy = { ...prev }
      if (value) copy[activeIndex] = value
      else delete copy[activeIndex]
      return copy
    })
    if (value.trim()) {
      setSelections((prev) => {
        if (!prev[activeIndex]) return prev
        const copy = { ...prev }
        delete copy[activeIndex]
        return copy
      })
    }
  }

  const answerAt = (index: number): string =>
    freeTexts[index]?.trim() || selectedAnswer(questions[index]!, selections[index])

  const allAnswered = questions.every((_, i) => Boolean(answerAt(i)))

  const decide = (decision: 'approve' | 'deny') => {
    const answers = decision === 'approve'
      ? questions.reduce<Record<string, string>>((acc, q, i) => {
          const answer = answerAt(i)
          if (answer) acc[q.question] = answer
          return acc
        }, {})
      : undefined
    setBusy(true)
    setFailure(null)
    void submitApproval(runId, ap.request_id, decision, 'exact', answers)
      .then((res) => setFailure(res.ok ? null : (res.message || '决策未送达，请重试')))
      .finally(() => setBusy(false))
  }

  if (resolved) {
    return (
      <div style={{ padding: '10px 12px', borderTop: '1px solid var(--line)' }}>
        {answered.length > 0 ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {answered.map(([label, answer]) => (
              <div key={label} style={{ display: 'flex', gap: 10, alignItems: 'flex-start', flexWrap: 'wrap' }}>
                <span style={{ fontSize: 11.5, color: 'var(--ink-400)', flex: 'none', minWidth: 72 }}>{label}</span>
                <span style={{ fontSize: 12.5, color: 'var(--ink-700)', flex: 1, minWidth: 160 }}>{answer}</span>
              </div>
            ))}
          </div>
        ) : (
          <div style={{ fontSize: 12.5, color: 'var(--ink-500)' }}>
            {ap.status === 'denied' ? '已拒绝作答' : '本次提问未记录作答'}
          </div>
        )}
      </div>
    )
  }

  return (
    <div style={{ borderTop: '1px solid var(--line)' }}>
      {questions.length > 1 && (
        <div style={{ display: 'flex', gap: 2, padding: '0 8px', borderBottom: '1px solid var(--line)', overflowX: 'auto' }}>
          {questions.map((q, i) => {
            const isActive = i === activeIndex
            return (
              <button
                key={i}
                onClick={() => setTab(i)}
                style={{
                  display: 'inline-flex', alignItems: 'center', gap: 5, whiteSpace: 'nowrap',
                  padding: '8px 10px', border: 'none', background: 'none', cursor: 'pointer',
                  fontSize: 12, fontWeight: isActive ? 600 : 500,
                  color: isActive ? 'var(--ink-800)' : 'var(--ink-500)',
                  boxShadow: isActive ? 'inset 0 -2px 0 var(--accent)' : 'none',
                }}
              >
                {answerAt(i) && <Icon.Check size={12} style={{ color: 'var(--ok)' }} />}
                {q.header || `问题 ${i + 1}`}
              </button>
            )
          })}
        </div>
      )}

      <div style={{ padding: '10px 12px' }}>
        <div style={{ fontSize: 12.5, fontWeight: 600, lineHeight: 1.7, color: 'var(--ink-800)', marginBottom: 8 }}>
          {active.question}
        </div>

        {active.responseType !== 'text' && active.options && active.options.length > 0 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 9 }}>
            {active.options.map((opt) => {
              const chosen = selections[activeIndex]?.includes(opt.label) ?? false
              return (
                <button
                  key={opt.label}
                  onClick={() => pick(opt.label)}
                  style={{
                    display: 'flex', alignItems: 'flex-start', gap: 9, width: '100%', textAlign: 'left',
                    padding: '9px 11px', cursor: 'pointer',
                    border: `1px solid ${chosen ? 'var(--accent)' : 'var(--line-2)'}`,
                    borderRadius: 9,
                    background: chosen ? 'var(--hover)' : 'var(--panel)',
                  }}
                >
                  <span
                    style={{
                      flex: 'none', marginTop: 2, width: 13, height: 13,
                      borderRadius: active.multiSelect ? 3 : '50%',
                      border: `1px solid ${chosen ? 'var(--accent)' : 'var(--ink-300)'}`,
                      background: chosen ? 'var(--accent)' : 'transparent',
                      display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
                    }}
                  >
                    {chosen && <Icon.Check size={9} style={{ color: 'var(--accent-ink)' }} />}
                  </span>
                  <span style={{ minWidth: 0 }}>
                    <span style={{ display: 'block', fontSize: 12.5, color: 'var(--ink-800)' }}>{opt.label}</span>
                    {opt.description && (
                      <span style={{ display: 'block', marginTop: 2, fontSize: 11.5, lineHeight: 1.6, color: 'var(--ink-500)' }}>
                        {opt.description}
                      </span>
                    )}
                  </span>
                </button>
              )
            })}
          </div>
        )}

        <label style={{ display: 'block', fontSize: 11.5, color: 'var(--ink-400)', marginBottom: 4 }}>
          {active.responseType === 'text' || !active.options?.length ? '你的回答' : '或输入自定义回复'}
        </label>
        <textarea
          value={freeTexts[activeIndex] ?? ''}
          onChange={(e) => typeFreeText(e.target.value)}
          placeholder={active.placeholder || '输入你的回答…'}
          rows={2}
          style={{
            width: '100%', boxSizing: 'border-box', resize: 'vertical',
            padding: '7px 9px', border: '1px solid var(--line-2)', borderRadius: 8,
            fontSize: 12.5, lineHeight: 1.6, color: 'var(--ink-800)',
            background: 'var(--panel)', fontFamily: 'inherit',
          }}
        />
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '0 12px 10px' }}>
        <Btn variant="primary" size="sm" onClick={() => decide('approve')} disabled={!allAnswered || busy}>
          提交
        </Btn>
        <Btn variant="ghost" size="sm" onClick={() => decide('deny')} disabled={busy}>
          拒绝
        </Btn>
        {failure ? (
          <span style={{ fontSize: 11.5, color: 'var(--danger)', marginLeft: 'auto' }}>{failure}</span>
        ) : (
          !allAnswered && questions.length > 1 && (
            <span style={{ fontSize: 11.5, color: 'var(--ink-400)', marginLeft: 'auto' }}>
              还有问题未回答
            </span>
          )
        )}
      </div>
    </div>
  )
}
