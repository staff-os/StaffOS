// Pure mapping helpers between our domain model (WorkbenchMessage +
// AgentRun) and assistant-ui's ThreadMessageLike. Kept free of React/stores
// so they can be unit-tested directly.
import type { ThreadMessageLike } from '@assistant-ui/react'
import type { AgentRun } from '@/store/agentRun'
import type { WorkbenchMessage } from '@/store/workbench'

/** One renderable turn in the conversation. */
export type WBItem =
  | { kind: 'user'; id: string; text: string; files?: { id: string; name: string }[]; time?: string }
  | { kind: 'assistant-text'; id: string; text: string; time?: string }
  | { kind: 'run'; id: string; run: AgentRun }
  | { kind: 'loading'; id: string }

/** True once a run carries renderable content (or a goal to render). */
function runRenderable(run: AgentRun | undefined): run is AgentRun {
  if (!run) return false
  return (
    !!run.goal ||
    !!run.thinking_text ||
    Object.keys(run.tool_calls).length > 0 ||
    !!run.final_answer ||
    run.status === 'running' ||
    run.status === 'planning'
  )
}

/**
 * Compose the ordered conversation from persisted messages + live/replayed runs.
 *
 * Each run is rendered as an **atomic turn**: its prompt comes from `run.goal`
 * (emitted as the leading user bubble) and its reply from the run itself. This
 * mirrors the proven portal renderer (WorkbenchChatView.vue) and deliberately
 * avoids correlating the `messages` array and the `runs` store by position —
 * that positional pairing was the source of recurring multi-turn scrambling.
 *
 * Ordering is taken from two reliable sources only:
 *   1. The persisted `messages` array (backend-ordered; agent messages with a
 *      replayed run render that run inline, reply-only, since the persisted
 *      user message already showed the prompt).
 *   2. The live run order `[...sessionRunIds, currentRunId]` — each not-yet-
 *      persisted run is appended after history, preceded by its goal bubble.
 *
 * Optimistic `temp-*` user messages are text-suppressed once their run carries
 * the goal (the run bubble renders the text), keeping only file attachments,
 * so the same prompt never appears twice.
 */
export function composeItems(args: {
  messages: WorkbenchMessage[]
  runs: Record<string, AgentRun>
  sessionRunIds: string[]
  currentRunId: string | null
  isStreaming?: boolean
}): WBItem[] {
  const { messages, runs, sessionRunIds, currentRunId, isStreaming } = args
  const items: WBItem[] = []
  const emittedRuns = new Set<string>()

  // The current run "owns" the optimistic prompt once it has a goal.
  const currentHasGoal = !!(currentRunId && runs[currentRunId]?.goal)

  // 1. Walk persisted + optimistic messages in their reliable array order.
  for (const m of messages) {
    // Optimistic final-answer placeholder — the run renders the answer.
    if (m.id.startsWith('agent-')) continue

    if (m.id.startsWith('temp-')) {
      // Optimistic user bubble. Once the current run carries the goal, the run
      // (emitted in step 2) renders the prompt via its goal; keep only file
      // attachments here so the text is not duplicated.
      if (currentHasGoal) {
        if (m.files && m.files.length > 0) {
          items.push({ kind: 'user', id: m.id, text: '', files: m.files, time: m.created_at })
        }
      } else {
        items.push({ kind: 'user', id: m.id, text: m.content, files: m.files, time: m.created_at })
      }
      continue
    }

    // Persisted agent message linked to a run: render the run reply-only in
    // place (the persisted user message just above already showed the prompt).
    if (m.sender_type === 'agent' && m.run_id) {
      const r = runs[m.run_id]
      if (runRenderable(r) && !emittedRuns.has(m.run_id)) {
        items.push({ kind: 'run', id: m.run_id, run: r })
        emittedRuns.add(m.run_id)
        continue
      }
    }

    // 空正文的 agent 消息只是后端用来把 run_id 挂进历史的占位（纯工具执行、
    // 审批超时这类没有回复正文的 run）。对应的 run 已在上面渲染过；渲染不出来
    // 时整条跳过，别在会话里留一个空气泡。
    if (m.sender_type === 'agent' && !m.content) continue

    if (m.sender_type === 'user') {
      items.push({ kind: 'user', id: m.id, text: m.content, files: m.files, time: m.created_at })
    } else {
      items.push({ kind: 'assistant-text', id: m.id, text: m.content, time: m.created_at })
    }
  }

  // 2. Append live runs in their reliable chronological order. Each run that
  //    wasn't already inlined above is emitted atomically: its goal as a user
  //    bubble (when present), then the run. A goal-less run (agent-initiated
  //    greeting) renders as a standalone reply.
  const emitRun = (rid: string) => {
    if (emittedRuns.has(rid)) return
    const run = runs[rid]
    if (!runRenderable(run)) return
    if (run.goal) items.push({ kind: 'user', id: `goal-${rid}`, text: run.goal, time: run.started_at ?? undefined })
    items.push({ kind: 'run', id: rid, run })
    emittedRuns.add(rid)
  }
  for (const rid of sessionRunIds) emitRun(rid)
  if (currentRunId) emitRun(currentRunId)

  // 3. Show an immediate "thinking" bubble while a send is in flight but no
  //    current run is renderable yet, so the user knows the message landed and
  //    a reply is coming.
  if (isStreaming && !(currentRunId && emittedRuns.has(currentRunId))) {
    items.push({ kind: 'loading', id: 'loading-current' })
  }

  return items
}

function runStatus(run: AgentRun): ThreadMessageLike['status'] {
  switch (run.status) {
    case 'running':
    case 'planning':
    case 'pending':
      return { type: 'running' }
    case 'completed':
      return { type: 'complete', reason: 'stop' }
    case 'failed':
      // Carry the run error into the message status so MessagePrimitive.Error
      // (ErrorPrimitive.Message reads status.error) renders a clear notice
      // instead of a silent failed turn.
      return {
        type: 'incomplete',
        reason: 'error',
        error: run.error || '执行过程中出现错误，运行已终止。',
      }
    case 'aborted':
      return { type: 'incomplete', reason: 'cancelled' }
    case 'paused':
      return { type: 'running' }
    default:
      return { type: 'complete', reason: 'stop' }
  }
}

// A message content part as accepted by ThreadMessageLike. The "like" type is
// intentionally loose, so we build a plain array and let the runtime validate.
type MessagePartLike = Extract<ThreadMessageLike['content'], readonly unknown[]>[number]

/** Map an AgentRun to an assistant ThreadMessageLike (reasoning + tools + text). */
export function runToThreadMessage(run: AgentRun): ThreadMessageLike {
  const parts: MessagePartLike[] = []

  if (run.thinking_text) {
    parts.push({ type: 'reasoning', text: run.thinking_text })
  }

  // tool_calls Record preserves insertion (invocation) order.
  for (const tc of Object.values(run.tool_calls)) {
    const failed = tc.status === 'failed'
    // A failed tool may carry only `error` (no `result`); fall back to it so
    // the failure always renders something instead of an empty tool block.
    const result =
      failed && tc.result === undefined && tc.error != null ? tc.error : tc.result
    parts.push({
      type: 'tool-call',
      toolCallId: tc.call_id,
      toolName: tc.name,
      // Non-standard field carried through assistant-ui's part converter
      // (it spreads unknown fields) so ToolFallback can distinguish
      // builtin / skill / mcp / plugin calls. Renderer degrades gracefully
      // if it ever stops being passed through.
      source: tc.source,
      args: tc.args ?? {},
      argsText: tc.args_raw || JSON.stringify(tc.args ?? {}),
      ...(tc.status !== 'running' ? { result } : {}),
      ...(failed ? { isError: true } : {}),
    } as MessagePartLike)
  }

  if (run.final_answer) {
    parts.push({ type: 'text', text: run.final_answer })
  }

  // Keep an empty running message non-empty so assistant-ui shows the
  // in-progress indicator rather than collapsing the bubble.
  if (parts.length === 0) parts.push({ type: 'text', text: '' })

  return {
    role: 'assistant',
    id: run.id,
    createdAt: run.started_at ? new Date(run.started_at) : new Date(),
    status: runStatus(run),
    content: parts,
  }
}

/** Map any WBItem to a ThreadMessageLike. */
export function convertItem(item: WBItem): ThreadMessageLike {
  if (item.kind === 'user') {
    const text = item.files && item.files.length > 0
      ? `${item.files.map((f) => f.name).join(', ')}\n${item.text}`.trim()
      : item.text
    return {
      role: 'user',
      id: item.id,
      content: [{ type: 'text', text }],
    }
  }
  if (item.kind === 'assistant-text') {
    return {
      role: 'assistant',
      id: item.id,
      status: { type: 'complete', reason: 'stop' },
      content: [{ type: 'text', text: item.text }],
    }
  }
  if (item.kind === 'loading') {
    // Empty running assistant bubble; the thread renders typing dots for it
    // (see AssistantMessage's `loading-` id handling).
    return {
      role: 'assistant',
      id: item.id,
      status: { type: 'running' },
      content: [{ type: 'text', text: '' }],
    }
  }
  return runToThreadMessage(item.run)
}
