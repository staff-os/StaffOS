// Ported verbatim from staffos-portal/src/types/agent-events.ts.
// Keep in sync with the backend Pydantic schema (app/schemas/agent_event.py).

// ── Enums ──────────────────────────────────────────────────────

export type RunStatus =
  | 'pending' | 'planning' | 'running' | 'paused'
  | 'completed' | 'failed' | 'aborted'

// 跑完了「为什么停」，与 RunStatus 正交：completed 有多种终点，UI 要区分。
//   end_turn        —— 答完了，进度区可以收起来
//   requires_action —— 停在等用户（调度反问、组队方案卡确认）
//   budget_reached  —— 撞了会话 token 上限，中途主动收尾；已交付的部分保留，
//                      但还有活没干完，得先调高预算
export type StopReason = 'end_turn' | 'requires_action' | 'budget_reached'

export type StepStatus =
  | 'pending' | 'running' | 'done' | 'failed' | 'skipped'

export type ToolSource = 'builtin' | 'skill' | 'mcp' | 'plugin' | 'shell'

export type ApprovalStatus = 'pending' | 'approved' | 'denied' | 'expired'

export type ArtifactKind =
  | 'file' | 'markdown' | 'table' | 'image'
  | 'html' | 'json' | 'chart'

// ── Reusable structures ────────────────────────────────────────

export interface PlanStep {
  id: string
  title: string
  status: StepStatus
  parent_id?: string | null
  estimated_seconds?: number | null
  summary?: string | null
}

export interface TokenUsage {
  input_tokens: number
  output_tokens: number
  cached_tokens: number
  cost_usd?: number | null
}

export interface Artifact {
  id: string
  kind: ArtifactKind
  name: string
  storage_key?: string | null
  url?: string | null
  content?: unknown
  mime_type?: string | null
  size?: number | null
  metadata: Record<string, unknown>
}

export type TaskStatus =
  | 'pending' | 'in_progress' | 'done' | 'blocked' | 'failed' | 'archived'

/** 任务的精简投影，随 task.* 事件下发。完整字段按需拉 /blackboard/tasks。 */
export interface TaskBrief {
  id: string
  seq: number | null
  title: string
  status: TaskStatus
  priority: string
  assignee_instance_id?: string | null
}

export interface Citation {
  id: string
  source_type: 'kb' | 'file' | 'url' | 'memory'
  source_id: string
  title: string
  snippet?: string | null
  location?: string | null
  /** source_type=kb 时的知识库 ID，用于跳转知识库页面（旧事件可能缺失） */
  kb_id?: string | null
}

// ── Event base ──────────────────────────────────────────────────

interface BaseEvent {
  event_id: number
  run_id: string
  ts: string // ISO-8601
}

// ── Events ──────────────────────────────────────────────────────

/**
 * 这一轮是谁发起的。与后端 `app/schemas/agent_event.py` 的 `RunTrigger` 对齐。
 *
 * `background_report` 是引擎自己开的一轮：后台任务跑完后的自动汇报，没有任何
 * 用户输入，所以它的 `goal` 是空的，在会话里渲染成一条独立回复。
 *
 * `external` 是外部系统经 API Key 打进来的一轮（后端 `api/external.py`）：发起方
 * 不是平台里的某个人，会话也不在工作台侧栏里，只在管理端的运行记录中出现。
 */
export type RunTrigger =
  | 'user'
  | 'schedule'
  | 'dispatch'
  | 'background_report'
  | 'external'

/**
 * 一条仍在实例里跑着的后台任务。随收尾事件走。
 *
 * 智能体把长任务丢进后台后就收尾本轮，界面上只剩一句「已完成」，而任务还要跑
 * 几十分钟——那段时间里没有任何轮次，不带这份快照的话用户分不出任务是跑完了
 * 还是还在后台跑。
 */
export interface BackgroundTaskInfo {
  task_id: string
  description: string
  task_type?: string
  /** epoch ms。用来显示「已运行 N 分钟」。 */
  started_at?: number
}

export interface RunStartedEvent extends BaseEvent {
  type: 'run.started'
  goal: string
  model: string
  agent: string
  // 回放存量事件时缺这个字段，消费方按 user 处理。
  trigger?: RunTrigger
}

export interface RunCompletedEvent extends BaseEvent {
  type: 'run.completed'
  usage: TokenUsage
  final_summary?: string | null
  // 回放存量事件时缺这个字段，消费方按 end_turn 处理。
  stop_reason?: StopReason
  /** null / 缺失 = 引擎没上报；空数组 = 上报了且都跑完了。两者不是一回事。 */
  background_tasks?: BackgroundTaskInfo[] | null
}

export interface RunErrorEvent extends BaseEvent {
  type: 'run.error'
  error: string
  retryable: boolean
  stack?: string | null
  background_tasks?: BackgroundTaskInfo[] | null
}

export interface RunAbortedEvent extends BaseEvent { type: 'run.aborted' }

export interface RunPausedEvent extends BaseEvent {
  type: 'run.paused'
  reason: string | null
}

export interface RunResumedEvent extends BaseEvent {
  type: 'run.resumed'
}

/**
 * 轮次级的一行状态，挂在 run 头部而不是某张工具卡片上。
 *
 * 没有工具在跑时的状态只有这条路报得出来——典型是上下文压缩，它恰恰常发生在
 * 两次工具调用之间。`message` 为空串表示清掉那行。
 */
export interface RunProgressEvent extends BaseEvent {
  type: 'run.progress'
  message: string
  /** 引擎侧的状态名（如 compacting），给图标用。 */
  phase: string | null
}

export interface PlanCreatedEvent extends BaseEvent {
  type: 'plan.created'
  steps: PlanStep[]
}

export interface PlanUpdatedEvent extends BaseEvent {
  type: 'plan.updated'
  steps: PlanStep[]
  reason?: string | null
}

export interface StepStartedEvent extends BaseEvent {
  type: 'step.started'
  step_id: string
}

export interface StepCompletedEvent extends BaseEvent {
  type: 'step.completed'
  step_id: string
  status: StepStatus
  summary?: string | null
}

export interface ThinkingDeltaEvent extends BaseEvent {
  type: 'thinking.delta'
  delta: string
  step_id?: string | null
}

export interface ToolInvokedEvent extends BaseEvent {
  type: 'tool.invoked'
  call_id: string
  step_id?: string | null
  name: string
  source: ToolSource
  args: Record<string, unknown>
}

export interface ToolArgsDeltaEvent extends BaseEvent {
  type: 'tool.args_delta'
  call_id: string
  delta: string
}

export interface ToolProgressEvent extends BaseEvent {
  type: 'tool.progress'
  call_id: string
  message: string
  percent?: number | null
}

export interface ToolCompletedEvent extends BaseEvent {
  type: 'tool.completed'
  call_id: string
  ok: boolean
  result?: unknown
  error?: string | null
  latency_ms: number
}

export interface ApprovalRequiredEvent extends BaseEvent {
  type: 'approval.required'
  request_id: string
  tool_name: string
  severity: string
  summary: string
  findings_count: number
  params_text?: string | null
  /** 未截断的结构化入参。只有需要渲染成交互表单的工具会带（AskUserQuestion）。 */
  params?: Record<string, unknown> | null
  exact_target?: string | null
  similar_target?: string | null
  expires_at?: string | null
}

export interface ApprovalResolvedEvent extends BaseEvent {
  type: 'approval.resolved'
  request_id: string
  status: ApprovalStatus
  scope?: string | null
  /** 交互型审批里用户的作答，问题 → 答案。 */
  answers?: Record<string, string> | null
}

export interface MessageDeltaEvent extends BaseEvent {
  type: 'message.delta'
  delta: string
}

export interface ArtifactCreatedEvent extends BaseEvent {
  type: 'artifact.created'
  artifact: Artifact
}

export interface CitationAddedEvent extends BaseEvent {
  type: 'citation.added'
  citation: Citation
}

export interface TaskCreatedEvent extends BaseEvent {
  type: 'task.created'
  task: TaskBrief
}

export interface TaskUpdatedEvent extends BaseEvent {
  type: 'task.updated'
  task: TaskBrief
  /** 变更字段名，驱动卡片的 "Updated" 徽章 */
  changed: string[]
}

export interface AgentHandoffEvent extends BaseEvent {
  type: 'agent.handoff'
  from: string
  to: string
  reason?: string | null
}

// ── Discriminated union ────────────────────────────────────────

export type AgentEvent =
  | RunStartedEvent | RunCompletedEvent | RunErrorEvent | RunAbortedEvent
  | RunPausedEvent | RunResumedEvent | RunProgressEvent
  | PlanCreatedEvent | PlanUpdatedEvent
  | StepStartedEvent | StepCompletedEvent
  | ThinkingDeltaEvent
  | ToolInvokedEvent | ToolArgsDeltaEvent | ToolProgressEvent | ToolCompletedEvent
  | ApprovalRequiredEvent | ApprovalResolvedEvent
  | MessageDeltaEvent
  | ArtifactCreatedEvent | CitationAddedEvent
  | TaskCreatedEvent | TaskUpdatedEvent
  | AgentHandoffEvent

export type AgentEventType = AgentEvent['type']
