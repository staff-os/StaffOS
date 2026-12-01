"""AgentEventEmitter — single funnel for producing, persisting, and SSE-encoding agent events."""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_run import AgentRun
from app.models.agent_run_event import AgentRunEvent
from app.schemas.agent_event import (
    AgentEvent,
    AgentHandoffEvent,
    ApprovalRequiredEvent,
    ApprovalResolvedEvent,
    ApprovalStatus,
    Artifact,
    ArtifactCreatedEvent,
    Citation,
    CitationAddedEvent,
    MessageDeltaEvent,
    PlanCreatedEvent,
    PlanStep,
    PlanUpdatedEvent,
    RunAbortedEvent,
    RunCompletedEvent,
    RunErrorEvent,
    RunPausedEvent,
    RunProgressEvent,
    RunResumedEvent,
    RunStartedEvent,
    StepCompletedEvent,
    StepStartedEvent,
    StepStatus,
    StopReason,
    TaskBrief,
    TaskCreatedEvent,
    TaskUpdatedEvent,
    ThinkingDeltaEvent,
    TokenUsage,
    ToolArgsDeltaEvent,
    ToolCompletedEvent,
    ToolInvokedEvent,
    ToolProgressEvent,
    ToolSource,
)
from app.services.agent_run_registry import agent_run_registry

# delta 类高频事件（message/thinking/tool args）批量落库阈值：达到任一即 flush。
# 目的：避免逐 token 的 DB commit 阻塞流式输出（SSE 始终即时发送）。
_BATCH_MAX_EVENTS = 32
_BATCH_INTERVAL_S = 0.25


class AgentEventEmitter:
    """Stateful per-run emitter. Persists every event then returns its SSE encoding."""

    def __init__(
        self,
        *,
        db: AsyncSession,
        session_id: str,
        user_id: str,
        instance_id: str | None,
        model: str,
        goal: str,
        parent_run_id: str | None = None,
        dispatch_run_id: str | None = None,
        trigger: str = "user",
    ):
        self.db = db
        # 谁发起了这一轮，见 AgentRun.trigger。默认 user：绝大多数调用方就是单聊。
        self.trigger = trigger
        self.session_id = session_id
        self.user_id = user_id
        self.instance_id = instance_id
        self.model = model
        self.goal = goal
        # run 树位置。普通单聊两者都为空；全局调度的顶层 run 只带 dispatch_run_id，
        # 被委派出去的子 run 两者都带。
        self.parent_run_id = parent_run_id
        self.dispatch_run_id = dispatch_run_id
        self.run_id: str = str(uuid.uuid4())
        self._next_id: int = 1
        # 批量落库状态：未提交事件计数 + 上次提交时刻 + 最后发出的事件号。
        self._uncommitted: int = 0
        self._last_commit_ts: float = time.monotonic()
        self._last_event_id: int = 0

    @classmethod
    async def for_existing_run(cls, db: AsyncSession, run) -> AgentEventEmitter:
        """Reconstruct an emitter bound to an existing AgentRun row.

        Used by pause/resume endpoints and by dispatch's confirm/takeover paths to
        keep emitting on a run someone else started.

        续号取 ``max(event_id)`` 而**不是** ``run.last_event_id``：后者只在 flush
        点更新，而 delta 类事件是攒着的 —— 一旦有别人（比如 orchestrator 停在建群
        方案卡上时那句 ``db.commit()``）把同一个 session 里 pending 的事件顺带落了
        库，表里的最大号就跑到了 ``last_event_id`` 前面。信任它续号会撞
        ``uq_agent_run_events_run_event``，而那是流中途的 IntegrityError，用户看到
        的是断流。多一次 SELECT 换一个不会错的号：这条路本来就低频。
        """
        self = cls.__new__(cls)
        self.db = db
        self.session_id = run.session_id
        self.user_id = run.user_id
        self.instance_id = run.instance_id
        self.model = run.model
        self.goal = run.goal
        self.run_id = run.id
        self.parent_run_id = run.parent_run_id
        self.dispatch_run_id = run.dispatch_run_id
        self.trigger = getattr(run, "trigger", None) or "user"
        persisted_max = (await db.execute(
            select(func.max(AgentRunEvent.event_id))
            .where(AgentRunEvent.run_id == run.id)
        )).scalar()
        self._next_id = max(run.last_event_id or 0, persisted_max or 0) + 1
        self._uncommitted = 0
        self._last_commit_ts = time.monotonic()
        self._last_event_id = self._next_id - 1
        return self

    # ── lifecycle ───────────────────────────────────────────

    async def start(self) -> str:
        self.db.add(AgentRun(
            id=self.run_id, session_id=self.session_id, user_id=self.user_id,
            instance_id=self.instance_id, goal=self.goal, model=self.model,
            status="running",
            parent_run_id=self.parent_run_id,
            dispatch_run_id=self.dispatch_run_id,
            trigger=self.trigger,
        ))
        await self.db.commit()
        agent_run_registry.register(self.run_id)
        return await self._emit(RunStartedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            goal=self.goal, model=self.model, agent=self.instance_id or "agent",
            trigger=self.trigger,
        ))

    async def run_progress(self, *, message: str, phase: str | None = None) -> str:
        """轮次级的一行状态。``message`` 为空串表示清掉它。

        与 :meth:`tool_progress` 的区别只在落点：那个挂在某张工具卡片上，这个挂在
        run 头部。没有工具在跑时的状态只有这条路报得出来。
        """
        return await self._emit(RunProgressEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            message=message, phase=phase,
        ))

    async def run_paused(self, *, reason: str | None = None) -> str:
        return await self._emit(RunPausedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(), reason=reason,
        ))

    async def run_resumed(self) -> str:
        return await self._emit(RunResumedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
        ))

    async def run_completed(self, *, input_tokens: int, output_tokens: int,
                             cached_tokens: int = 0,
                             final_summary: str | None = None,
                             stop_reason: StopReason = StopReason.END_TURN,
                             background_tasks: list[dict] | None = None) -> str:
        """收尾一个成功的轮次。

        ``background_tasks`` 是收尾时刻仍在实例里跑着的后台任务（引擎自己派的长
        任务，本轮结束后还会继续跑）。它跟着收尾事件走而不是单开一条通道：这个
        集合只会在轮次边界上变——任务启动在某一轮之内，任务结束会触发下一轮——
        所以每轮各带一份，前端就一直知道「还有几个在后台跑」。空列表是有意义的
        信号（都跑完了），``None`` 表示这个引擎压根没上报。
        """
        sse = await self._emit(RunCompletedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            usage=TokenUsage(input_tokens=input_tokens,
                             output_tokens=output_tokens,
                             cached_tokens=cached_tokens),
            final_summary=final_summary,
            stop_reason=stop_reason,
            background_tasks=background_tasks,
        ))
        await self._finalize(status="completed",
                             stop_reason=stop_reason,
                             input_tokens=input_tokens,
                             output_tokens=output_tokens,
                             cached_tokens=cached_tokens)
        await self._notify_webhooks(stop_reason)
        return sse

    async def _notify_webhooks(self, stop_reason: StopReason) -> None:
        """把「停下来等人」「撞了预算」推给订阅方。

        挂在 ``run_completed`` 而不是各个调用点：它是所有 stop_reason 的唯一收口
        点，工作台单聊、编排、定时任务、子智能体四条路都从这里过。

        ``end_turn`` 不推 —— 那是每一轮正常结束都会发生的事，推它等于把 webhook
        变成一条全量事件流，而这条通道明确不是干那个的。
        """
        from app.services import webhook_delivery

        event = {
            StopReason.REQUIRES_ACTION: webhook_delivery.EVENT_RUN_REQUIRES_ACTION,
            StopReason.BUDGET_REACHED: webhook_delivery.EVENT_RUN_BUDGET_REACHED,
        }.get(stop_reason)
        if event is None or not self.instance_id:
            return
        await webhook_delivery.dispatch_event(
            event, instance_id=self.instance_id, object_id=self.run_id,
        )

    async def run_error(self, error: str, *, retryable: bool = False,
                        input_tokens: int = 0, output_tokens: int = 0,
                        cached_tokens: int = 0,
                        background_tasks: list[dict] | None = None) -> str:
        """收尾一个失败的轮次。**用量照记**。

        失败的轮次一样烧了 token：模型已经把上下文读进去、也已经吐了一部分内容，
        错误往往发生在这之后。不记的话反复失败就能绕过预算上限——而「反复失败」
        恰恰是最该被拦下的那种跑法。

        预算聚合不按 status 过滤（``session_budget`` 只按 session_id 求和），
        所以这里写进去就自动计入，不必再改门禁那一侧。

        拿不到用量时按 0 记，与此前行为一致：实例重启、隧道断连这类收尾本来就
        没有用量可带。
        """
        sse = await self._emit(RunErrorEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            error=error, retryable=retryable,
            background_tasks=background_tasks,
        ))
        await self._finalize(status="failed",
                             input_tokens=input_tokens,
                             output_tokens=output_tokens,
                             cached_tokens=cached_tokens)
        return sse

    async def run_aborted(self) -> str:
        sse = await self._emit(RunAbortedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
        ))
        await self._finalize(status="aborted")
        return sse

    # ── planning ────────────────────────────────────────────

    async def plan_created(self, steps: list[PlanStep]) -> str:
        return await self._emit(PlanCreatedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(), steps=steps,
        ))

    async def plan_updated(self, steps: list[PlanStep], *, reason: str | None = None) -> str:
        return await self._emit(PlanUpdatedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            steps=steps, reason=reason,
        ))

    # ── steps ───────────────────────────────────────────────

    async def step_started(self, step_id: str) -> str:
        return await self._emit(StepStartedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(), step_id=step_id,
        ))

    async def step_completed(self, step_id: str, *, status: StepStatus,
                              summary: str | None = None) -> str:
        return await self._emit(StepCompletedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            step_id=step_id, status=status, summary=summary,
        ))

    # ── thinking ────────────────────────────────────────────

    async def thinking_delta(self, delta: str, *, step_id: str | None = None) -> str:
        return await self._emit(ThinkingDeltaEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            delta=delta, step_id=step_id,
        ), bufferable=True)

    # ── tools ───────────────────────────────────────────────

    async def tool_invoked(self, *, call_id: str, name: str,
                            source: ToolSource, args: dict[str, Any],
                            step_id: str | None = None) -> str:
        return await self._emit(ToolInvokedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            call_id=call_id, step_id=step_id, name=name, source=source, args=args,
        ))

    async def tool_args_delta(self, *, call_id: str, delta: str) -> str:
        return await self._emit(ToolArgsDeltaEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            call_id=call_id, delta=delta,
        ), bufferable=True)

    async def tool_progress(self, *, call_id: str, message: str,
                             percent: float | None = None) -> str:
        return await self._emit(ToolProgressEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            call_id=call_id, message=message, percent=percent,
        ))

    async def tool_completed(self, *, call_id: str, ok: bool, latency_ms: int,
                              result: Any | None = None,
                              error: str | None = None) -> str:
        return await self._emit(ToolCompletedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            call_id=call_id, ok=ok, result=result, error=error,
            latency_ms=latency_ms,
        ))

    # ── tool approval ───────────────────────────────────────

    async def approval_required(self, *, request_id: str, tool_name: str,
                                 severity: str, summary: str,
                                 findings_count: int = 0,
                                 params_text: str | None = None,
                                 params: dict | None = None,
                                 exact_target: str | None = None,
                                 similar_target: str | None = None,
                                 expires_at: datetime | None = None) -> str:
        return await self._emit(ApprovalRequiredEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            request_id=request_id, tool_name=tool_name, severity=severity,
            summary=summary, findings_count=findings_count,
            params_text=params_text, params=params, exact_target=exact_target,
            similar_target=similar_target, expires_at=expires_at,
        ))

    async def approval_resolved(self, *, request_id: str, status: ApprovalStatus,
                                 scope: str | None = None,
                                 answers: dict[str, str] | None = None) -> str:
        return await self._emit(ApprovalResolvedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            request_id=request_id, status=status, scope=scope, answers=answers,
        ))

    # ── final answer ────────────────────────────────────────

    async def message_delta(self, delta: str) -> str:
        return await self._emit(MessageDeltaEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(), delta=delta,
        ), bufferable=True)

    # ── multi-agent ─────────────────────────────────────────

    async def agent_handoff(
        self, *, from_agent: str, to_agent: str, reason: str | None = None,
    ) -> str:
        """标记接下来的输出换人了。

        一条调度 run 的流里会混进多位员工的产出，没有这个标记前端无法归属发言人。
        """
        return await self._emit(AgentHandoffEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            from_agent=from_agent, to_agent=to_agent, reason=reason,
        ))

    # ── artifacts / citations ───────────────────────────────

    async def artifact_created(self, artifact: Artifact) -> str:
        return await self._emit(ArtifactCreatedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(), artifact=artifact,
        ))

    async def citation_added(self, citation: Citation) -> str:
        return await self._emit(CitationAddedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(), citation=citation,
        ))

    # ── workspace tasks ─────────────────────────────────────

    async def task_created(self, task: TaskBrief) -> str:
        return await self._emit(TaskCreatedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(), task=task,
        ))

    async def task_updated(self, task: TaskBrief, *, changed: list[str]) -> str:
        return await self._emit(TaskUpdatedEvent(
            event_id=self._tick(), run_id=self.run_id, ts=_now(),
            task=task, changed=changed,
        ))

    # ── internals ───────────────────────────────────────────

    def _tick(self) -> int:
        n = self._next_id
        self._next_id += 1
        return n

    async def _emit(self, event: AgentEvent, *, bufferable: bool = False) -> str:
        """Persist + SSE-encode an event.

        SSE 编码始终立即返回，保证流式即时性。delta 类高频事件（bufferable=True）
        累积进内存事务、按阈值批量 commit，避免逐 token 的 DB 往返阻塞输出；其余
        事件立即 commit，保证运行状态与断线重放及时落库。批量未达阈值的尾部 delta
        会在下一个非缓冲事件（如 run.completed）到来时一并落库。
        """
        self.db.add(AgentRunEvent(
            run_id=self.run_id, event_id=event.event_id,
            type=event.type, payload=event.model_dump(mode="json", by_alias=True),
        ))
        self._uncommitted += 1
        self._last_event_id = event.event_id

        must_commit = (
            not bufferable
            or self._uncommitted >= _BATCH_MAX_EVENTS
            or (time.monotonic() - self._last_commit_ts) >= _BATCH_INTERVAL_S
        )
        if must_commit:
            await self.flush()
        return encode_sse(event)

    async def flush(self) -> None:
        """把攒着的 delta 落库，并把 ``last_event_id`` 对齐到已发出的最后一号。

        每一个「这条流到此为止、但 run 还活着等着别人接手」的出口都要调它 ——
        典型的是编排停在建群方案卡上。不调的话 ``last_event_id`` 会停在最后一个
        非缓冲事件上，而外层的 ``db.commit()`` 早把 pending 的 delta 一起落了库，
        两个数从此对不上：``/runs/{id}`` 报的进度是假的，接手方按它续号会撞唯一
        约束。
        """
        if self._uncommitted == 0:
            return
        await self.db.execute(
            update(AgentRun).where(AgentRun.id == self.run_id)
            .values(last_event_id=self._last_event_id)
        )
        await self.db.commit()
        self._uncommitted = 0
        self._last_commit_ts = time.monotonic()

    async def _finalize(self, *, status: str,
                         stop_reason: StopReason | None = None,
                         input_tokens: int = 0, output_tokens: int = 0,
                         cached_tokens: int = 0) -> None:
        await self.db.execute(
            update(AgentRun).where(AgentRun.id == self.run_id)
            .values(
                status=status,
                # 只有 completed 会带值；failed/aborted 的原因由 status 表达。
                stop_reason=stop_reason.value if stop_reason else None,
                finished_at=_now(),
                usage_input_tokens=input_tokens,
                usage_output_tokens=output_tokens,
                usage_cached_tokens=cached_tokens,
            )
        )
        await self.db.commit()
        agent_run_registry.unregister(self.run_id)

        # run 没跑完的话，本轮推到 in_progress 的黑板任务会永远挂着，污染任务面板
        # 与成功率统计。收敛点放这里而不是各个 yield run_aborted/run_error 之前：
        # 中断路径有七处（取消、隧道断连、客户端断开、流异常、abort 端点……），
        # 逐处插入必然漏一处，而 _finalize 是所有收尾的唯一必经之路。
        if status in ("failed", "aborted"):
            from app.services.session_tasks import block_dangling_tasks

            await block_dangling_tasks(
                run_id=self.run_id,
                reason="对话中断，任务未完成",
            )


def usage_from_payload(payload: dict) -> tuple[int, int, int]:
    """从隧道收尾帧的 payload 里取本轮用量，返回 ``(input, output, cached)``。

    ``chat.response.done`` 与 ``chat.response.error`` 同一个口径——失败的轮次一样
    烧了 token。两条消费链路（工作台单聊、定时任务）也共用这一份，免得取数口径
    在四个地方各写一遍、改一处漏三处。
    """
    usage = payload.get("usage") or {}
    return (
        int(usage.get("input_tokens") or 0),
        int(usage.get("output_tokens") or 0),
        int(usage.get("cached_tokens") or 0),
    )


def encode_sse(event: AgentEvent) -> str:
    payload = event.model_dump(mode="json", by_alias=True)
    return (
        f"id: {event.event_id}\n"
        f"event: agent\n"
        f"data: {json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n\n"
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)
