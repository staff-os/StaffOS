"""Agent run event schema — typed events streamed via SSE to the workbench UI.

Single source of truth for both backend emit and frontend reducer. Keep small
and stable; new event types require a versioned migration of consumers.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# ── Enums ─────────────────────────────────────────────────────────


class RunStatus(str, Enum):
    PENDING = "pending"
    PLANNING = "planning"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    ABORTED = "aborted"


class StopReason(str, Enum):
    """``run.completed`` 的收尾原因，与「跑没跑完」正交。

    ``RunStatus.COMPLETED`` 只说这一轮跑到了终点，但终点有两种，UI 上要长得不
    一样：答完了可以把进度区收起来，停下来等用户则要把输入口顶到眼前。此前两者
    都是 ``completed``，前端区分不了。

    新增取值时同步改 ``services/workbench/src/lib/agent-events.ts``。
    """

    # 这一轮的活干完了，没有待办
    END_TURN = "end_turn"
    # 停下来等用户：调度反问待答（clarifying）、组队方案卡待确认（awaiting_confirm）
    REQUIRES_ACTION = "requires_action"
    # 撞上会话 token 预算，主动收尾。只有**已经起来的 run 在中途**撞上限才会记
    # 这个值——起 run 之前就被门禁拦下的直接返 409，不为了凑一个 stop_reason 去
    # 造一条空 run。见 app.services.session_budget。
    BUDGET_REACHED = "budget_reached"


class RunTrigger(str, Enum):
    """这一轮是谁发起的。落库到 ``AgentRun.trigger``。

    过去「一次用户消息一个 run」是隐含前提（见 docs/智能工作台-P0事件协议.md §0），
    结果定时任务、编排、以及引擎自己开的那种轮次在库里与用户提问长得一模一样。

    新增取值时同步改 ``services/workbench/src/lib/agent-events.ts``。
    """

    # 用户在会话里发了一条消息
    USER = "user"
    # 定时任务 / 主动跟进触发（见 instance_schedule_service）
    SCHEDULE = "schedule"
    # 统一工作入口的编排（见 dispatch/orchestrator）
    DISPATCH = "dispatch"
    # 引擎自己开的一轮：后台任务跑完后的自动汇报，没有任何用户输入。
    # 见 services/pushed_run_service.py
    BACKGROUND_REPORT = "background_report"
    # 外部系统经 API Key 调进来的一轮（见 api/external.py）。发起方不是平台里的
    # 某个人，出了问题要能一眼分出「是集成打进来的」还是「有人在工作台点的」。
    EXTERNAL = "external"


class BackgroundTaskInfo(BaseModel):
    """一条仍在实例里跑着的后台任务。

    随收尾事件走，见 :meth:`AgentEventEmitter.run_completed`。前端据此在会话里挂
    一条「N 个后台任务运行中」的横幅——那段时间里没有任何轮次，不带这份快照的话
    用户看到的就只是一句「已完成」，分不出任务是跑完了还是还在后台跑。
    """

    task_id: str
    description: str = ""
    task_type: str = ""
    #: epoch ms，前端据此显示「已运行 N 分钟」。
    started_at: int = 0


class StepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class ToolSource(str, Enum):
    BUILTIN = "builtin"
    SKILL = "skill"
    MCP = "mcp"
    PLUGIN = "plugin"
    # Shell/终端命令。执行命令与调用普通内置工具的风险不是一个量级，工作台要
    # 让用户一眼分辨，所以单独成一类而不是并进 BUILTIN。
    SHELL = "shell"


class ArtifactKind(str, Enum):
    FILE = "file"
    MARKDOWN = "markdown"
    TABLE = "table"
    IMAGE = "image"
    HTML = "html"
    JSON = "json"
    CHART = "chart"


# ── Reusable structures ───────────────────────────────────────────


class PlanStep(BaseModel):
    id: str
    title: str
    status: StepStatus = StepStatus.PENDING
    parent_id: str | None = None  # for nested steps
    estimated_seconds: int | None = None
    summary: str | None = None


class TokenUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float | None = None


class Artifact(BaseModel):
    id: str
    kind: ArtifactKind
    name: str
    # For FILE/IMAGE: storage_key or url; for inline content (md/json/table): content
    storage_key: str | None = None
    url: str | None = None
    content: Any | None = None
    mime_type: str | None = None
    size: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class Citation(BaseModel):
    id: str
    source_type: Literal["kb", "file", "url", "memory"]
    source_id: str
    title: str
    snippet: str | None = None
    location: str | None = None  # e.g. "page 3" / "L42-L58"
    kb_id: str | None = None  # source_type=kb 时的知识库 ID，前端据此跳转知识库页面


# ── Base event ────────────────────────────────────────────────────


class _BaseEvent(BaseModel):
    """Common fields every event carries.

    `event_id` is monotonically increasing per (run_id), used by clients to
    resume via `?since=<event_id>` after reconnection.
    """

    model_config = ConfigDict(frozen=True)

    event_id: int
    run_id: str
    ts: datetime


# ── Lifecycle events ──────────────────────────────────────────────


class RunStartedEvent(_BaseEvent):
    type: Literal["run.started"] = "run.started"
    goal: str
    model: str
    agent: str  # primary agent name / instance id
    # 存量事件回放时缺这个字段，按 user 补齐，与旧行为一致。
    trigger: RunTrigger = RunTrigger.USER


class RunCompletedEvent(_BaseEvent):
    type: Literal["run.completed"] = "run.completed"
    usage: TokenUsage
    final_summary: str | None = None
    # 默认 end_turn：绝大多数收尾就是答完了，只有调度挂起那两处需要显式传值。
    # 存量事件回放时缺这个字段，pydantic 按默认值补齐，语义与旧行为一致。
    stop_reason: StopReason = StopReason.END_TURN
    # 收尾时刻仍在实例里跑着的后台任务。None = 引擎没上报（老 bridge），
    # 空列表 = 上报了且都跑完了，两者对前端不是一回事。
    background_tasks: list[BackgroundTaskInfo] | None = None


class RunErrorEvent(_BaseEvent):
    type: Literal["run.error"] = "run.error"
    error: str
    retryable: bool = False
    stack: str | None = None
    background_tasks: list[BackgroundTaskInfo] | None = None


class RunAbortedEvent(_BaseEvent):
    type: Literal["run.aborted"] = "run.aborted"


class RunProgressEvent(_BaseEvent):
    """轮次级的一行状态。

    与 ``tool.progress`` 的区别只在落点：那个必须挂在某张工具卡片上，这个挂在
    run 头部。没有工具在跑时的状态（典型是上下文压缩）只有这条路能报——而压缩
    恰恰常发生在两次工具调用之间。

    ``message`` 为空串表示**清掉**当前那行。它不挂在任何一张会自己结束的卡片上，
    没有别的收尾时机；run 结束时前端也应一并清掉。
    """

    type: Literal["run.progress"] = "run.progress"
    message: str
    #: 引擎侧的状态名（如 ``compacting``），给前端换图标用。可空。
    phase: str | None = None


class RunPausedEvent(_BaseEvent):
    type: Literal["run.paused"] = "run.paused"
    reason: str | None = None


class RunResumedEvent(_BaseEvent):
    type: Literal["run.resumed"] = "run.resumed"


# ── Planning ──────────────────────────────────────────────────────


class PlanCreatedEvent(_BaseEvent):
    type: Literal["plan.created"] = "plan.created"
    steps: list[PlanStep]


class PlanUpdatedEvent(_BaseEvent):
    type: Literal["plan.updated"] = "plan.updated"
    steps: list[PlanStep]
    reason: str | None = None


# ── Step execution ────────────────────────────────────────────────


class StepStartedEvent(_BaseEvent):
    type: Literal["step.started"] = "step.started"
    step_id: str


class StepCompletedEvent(_BaseEvent):
    type: Literal["step.completed"] = "step.completed"
    step_id: str
    status: StepStatus  # done / failed / skipped
    summary: str | None = None


# ── Thinking ──────────────────────────────────────────────────────


class ThinkingDeltaEvent(_BaseEvent):
    """Streaming chunk of the model's reasoning trace.

    UI MUST default to collapsed; only render on user expand.
    """

    type: Literal["thinking.delta"] = "thinking.delta"
    delta: str
    step_id: str | None = None


# ── Tool calls ────────────────────────────────────────────────────


class ToolInvokedEvent(_BaseEvent):
    type: Literal["tool.invoked"] = "tool.invoked"
    call_id: str
    step_id: str | None = None
    name: str            # e.g. "sql.query"
    source: ToolSource
    args: dict[str, Any]


class ToolArgsDeltaEvent(_BaseEvent):
    """Streaming chunk of a tool call's arguments JSON, surfaced in real time.

    Each delta is appended to the in-progress arguments string for ``call_id``.
    The full string is only guaranteed to be valid JSON once the upstream
    stream finishes; UIs should display it raw until then.
    """

    type: Literal["tool.args_delta"] = "tool.args_delta"
    call_id: str
    delta: str


class ToolProgressEvent(_BaseEvent):
    type: Literal["tool.progress"] = "tool.progress"
    call_id: str
    message: str
    percent: float | None = None  # 0..100


class ToolCompletedEvent(_BaseEvent):
    type: Literal["tool.completed"] = "tool.completed"
    call_id: str
    ok: bool
    result: Any | None = None
    error: str | None = None
    latency_ms: int


# ── Tool approval ─────────────────────────────────────────────────


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"


class ApprovalRequiredEvent(_BaseEvent):
    """A guarded tool call is blocked waiting for the user's decision.

    Emitted by engines with a tool-guard layer (qwenpaw). The run stays alive
    while the engine blocks, so the UI must offer approve/deny actions before
    ``expires_at`` or the engine denies the call on timeout.
    """

    type: Literal["approval.required"] = "approval.required"
    request_id: str
    tool_name: str
    severity: str  # INFO / LOW / MEDIUM / HIGH / CRITICAL
    summary: str  # markdown risk findings
    findings_count: int = 0
    params_text: str | None = None  # pretty-printed tool arguments (truncated)
    # Untruncated structured arguments, sent only for tools the UI renders as an
    # interactive form (AskUserQuestion). params_text is capped at 2000 chars and
    # stops being valid JSON once cut, so the form cannot be built from it.
    params: dict[str, Any] | None = None
    exact_target: str | None = None  # what "approve once" records
    similar_target: str | None = None  # what "always allow" records
    expires_at: datetime | None = None


class ApprovalResolvedEvent(_BaseEvent):
    type: Literal["approval.resolved"] = "approval.resolved"
    request_id: str
    status: ApprovalStatus
    scope: str | None = None  # exact / similar, only for approvals
    # What the user answered on an interactive approval, question -> answer.
    # Persisted so the card can still show the answers after a page reload.
    answers: dict[str, str] | None = None


# ── Final answer streaming ────────────────────────────────────────


class MessageDeltaEvent(_BaseEvent):
    type: Literal["message.delta"] = "message.delta"
    delta: str


# ── Artifacts & citations ─────────────────────────────────────────


class ArtifactCreatedEvent(_BaseEvent):
    type: Literal["artifact.created"] = "artifact.created"
    artifact: Artifact


class CitationAddedEvent(_BaseEvent):
    type: Literal["citation.added"] = "citation.added"
    citation: Citation


# ── Workspace tasks ───────────────────────────────────────────────


class TaskBrief(BaseModel):
    """任务的精简投影，与 app.schemas.workspace.TaskBrief 保持同构。

    这里重新声明而不是直接复用，是为了让本模块保持"事件协议自包含"——
    协议消费方（前端 reducer）不该被工作区领域模型的演进牵着走。

    两个同名类不可互相传递（pydantic 按类型校验，传错会直接抛
    ValidationError）。跨层一律经 dict 转换：领域层 -> 信封 dict -> 本类。
    """

    id: str
    seq: int | None = None
    title: str
    status: str
    priority: str
    assignee_instance_id: str | None = None

    model_config = ConfigDict(frozen=True)


class TaskCreatedEvent(_BaseEvent):
    type: Literal["task.created"] = "task.created"
    task: TaskBrief


class TaskUpdatedEvent(_BaseEvent):
    type: Literal["task.updated"] = "task.updated"
    task: TaskBrief
    # 变更字段名，前端据此显示 "Updated" 徽章。
    changed: list[str] = Field(default_factory=list)


# ── Multi-agent handoff ───────────────────────────────────────────


class AgentHandoffEvent(_BaseEvent):
    type: Literal["agent.handoff"] = "agent.handoff"
    from_agent: str = Field(alias="from")
    to_agent: str = Field(alias="to")
    reason: str | None = None

    model_config = ConfigDict(frozen=True, populate_by_name=True)


# ── Discriminated union ───────────────────────────────────────────


AgentEvent = Annotated[
    RunStartedEvent | RunCompletedEvent | RunErrorEvent | RunAbortedEvent | RunPausedEvent | RunResumedEvent | RunProgressEvent | PlanCreatedEvent | PlanUpdatedEvent | StepStartedEvent | StepCompletedEvent | ThinkingDeltaEvent | ToolInvokedEvent | ToolArgsDeltaEvent | ToolProgressEvent | ToolCompletedEvent | ApprovalRequiredEvent | ApprovalResolvedEvent | MessageDeltaEvent | ArtifactCreatedEvent | CitationAddedEvent | TaskCreatedEvent | TaskUpdatedEvent | AgentHandoffEvent,
    Field(discriminator="type"),
]


class AgentEventEnvelope(BaseModel):
    """Wrapper for SSE serialization & persistence."""

    event: AgentEvent
