"""Agent Trace — 把散在三处的执行痕迹归并成可钻取的审计视图。

平台其实一直在记这些事，只是记在互不相识的三个地方：

- ``agent_run_events`` 有完整的事件流（工具入参、shell 命令、结果、耗时），
  但此前只服务于断线重放，按 ``run_id + since`` 顺序吐给前端；
- ``llm_usage_logs`` 有每一次模型调用，但只认到实例，认不到会话；
- ``workbench_sessions`` / ``agent_runs`` 有会话与轮次的骨架。

这里做的是归并：轮次是骨架，事件流折成 span，模型调用按时间挂回所属轮次。
组装放在后端而不是前端，是因为检索与详情要用同一套归并规则 —— 两处各写一遍，
迟早会在「这条算不算失败」上给出两种答案。

命名约定：``session_key`` 是引擎看到的那个键（单聊即会话 id，调度链路是
``dispatch-<id>``），``session_id`` 是平台的会话主键。两者只在这里换算。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_run import AgentRun
from app.models.agent_run_event import AgentRunEvent
from app.models.instance import Instance
from app.models.llm_usage_log import LlmUsageLog
from app.models.user import User
from app.models.workbench_session import WorkbenchSession

logger = logging.getLogger(__name__)

# 会在模型请求头里带 `x-staffos-session-key` 的引擎。
#
# dataagent 由派生镜像的构建期补丁注入（`artifacts/dataagent-image/`），
# 上游仓库不动，见 docs/细粒度日志审计.md §6。名单外的引擎走推断归位 ——
# 拿 instance_id 加轮次时间区间反推，精度边界见 `Attribution`。
#
# 这张名单只影响**会话级**的「是否精确归位」提示。单次调用的归属仍按有没有真的
# 收到会话键逐条判定：跑着补丁之前旧镜像的实例，调用照样落 inferred，
# 不会因为引擎在名单里就被说成精确。
SESSION_TRACE_ENGINES: frozenset[str] = frozenset({"dataagent"})


class Attribution:
    """一次模型调用是怎么归到这个会话的。审计不能只给结论、不给依据。"""

    # 引擎带回了会话键，一一对应
    EXACT = "exact"
    # 没有会话键，靠 instance + 轮次时间区间反推，且当时该实例只有这一路在跑
    INFERRED = "inferred"
    # 同上，但当时该实例有多个会话/轮次在跑，谁都可能是它
    AMBIGUOUS = "ambiguous"

# 记账发生在响应结束后的 finally 里，落库时刻可能比 run 的收尾晚一点点。
# 不给宽限的话，一轮里最后那次调用会掉出区间、变成「未归位」。
_RUN_BOUNDARY_GRACE = timedelta(seconds=5)

# 逐 token 事件不进 span 列表：一轮动辄上千条，展开既没人看得完，也会把
# 响应体撑爆。它们只用来拼回最终文本，以及在 span 上标一句「由多少片组成」。
_DELTA_TYPES = frozenset({"message.delta", "thinking.delta", "tool.args_delta"})

_ERROR_EVENT_TYPES = frozenset({"run.error", "run.aborted"})


def session_keys_for(session_id: str) -> list[str]:
    """一个会话在引擎侧可能以哪些键出现。

    单聊直接用会话 id；调度链路加了 ``dispatch-`` 前缀（见
    ``services/dispatch/orchestrator.py``）。两种都要查，否则统一工作入口
    那批会话的模型调用会整体查不到。
    """
    return [session_id, f"dispatch-{session_id}"]


def session_id_from_key(session_key: str) -> str:
    """引擎侧的键 → 平台会话 id。"""
    return session_key.removeprefix("dispatch-")


@dataclass
class TraceSpan:
    """审计视图里的一个可展开节点。

    ``kind`` 决定前端怎么渲染，``detail`` 是该类型自己的负载。原文不放这里 ——
    列表接口要能一次拉完整轮，带上几十份 32KB 的 prompt 就没法看了，
    要原文走详情接口。
    """

    id: str
    kind: str  # message | thinking | tool | llm | step | event
    title: str
    status: str  # ok | error | running | unknown
    started_at: datetime | None = None
    duration_ms: int | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "status": self.status,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "duration_ms": self.duration_ms,
            "detail": self.detail,
        }


def _preview(value: Any, limit: int = 200) -> str:
    """给 span 标题用的一句话摘要。"""
    if value is None:
        return ""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text[:limit] + "…" if len(text) > limit else text


def _tool_title(name: str, args: dict[str, Any] | None) -> str:
    """工具 span 的标题。

    shell 执行不需要单独的通道：Bash / PowerShell 的命令原文就在 args 里，
    把它提到标题上，审计页扫一眼列表就能看见执行了什么，不必逐个展开。
    """
    if not isinstance(args, dict):
        return name
    for key in ("command", "cmd", "script", "file_path", "path", "pattern", "query"):
        if args.get(key):
            return f"{name}: {_preview(args[key], 120)}"
    return name


def _build_run_spans(events: list[AgentRunEvent]) -> list[TraceSpan]:
    """把一轮的扁平事件流折成 span 列表。

    只折一层：截图里的形态就是「轮次 → 一串子 span」，再往下嵌套并不会让
    排查更快，反而要多点几次。step 事件当作普通节点排进去。
    """
    spans: list[TraceSpan] = []
    pending_tools: dict[str, TraceSpan] = {}
    text_spans: dict[str, TraceSpan] = {}

    for ev in events:
        payload = ev.payload if isinstance(ev.payload, dict) else {}
        ts = _event_ts(payload, ev)

        if ev.type in _DELTA_TYPES:
            _absorb_delta(ev.type, payload, ts, text_spans, spans)
            continue

        if ev.type == "tool.invoked":
            call_id = str(payload.get("call_id") or ev.event_id)
            span = TraceSpan(
                id=f"tool-{call_id}",
                kind="tool",
                title=_tool_title(str(payload.get("name") or "工具"), payload.get("args")),
                # 只有 invoked 没有 completed 的，是执行中断在这里 —— 不能丢掉，
                # 那往往正是要查的那一步。
                status="running",
                started_at=ts,
                detail={
                    "name": payload.get("name"),
                    "source": payload.get("source"),
                    "call_id": call_id,
                    "args_preview": _preview(payload.get("args"), 400),
                },
            )
            pending_tools[call_id] = span
            spans.append(span)
            continue

        if ev.type == "tool.completed":
            call_id = str(payload.get("call_id") or "")
            span = pending_tools.pop(call_id, None)
            ok = bool(payload.get("ok"))
            if span is None:
                # 配不上 invoked（引擎重启、事件丢帧）也要留痕，不能静默吞掉。
                span = TraceSpan(
                    id=f"tool-{call_id or ev.event_id}",
                    kind="tool",
                    title=f"工具回执（无对应调用）: {call_id}",
                    status="ok" if ok else "error",
                    started_at=ts,
                )
                spans.append(span)
            span.status = "ok" if ok else "error"
            span.duration_ms = payload.get("latency_ms")
            span.detail.update({
                "ok": ok,
                "error": payload.get("error"),
                "result_preview": _preview(payload.get("result"), 400),
            })
            continue

        spans.append(TraceSpan(
            id=f"ev-{ev.event_id}",
            kind="step" if ev.type.startswith("step.") else "event",
            title=_event_title(ev.type, payload),
            status="error" if ev.type in _ERROR_EVENT_TYPES else "ok",
            started_at=ts,
            detail={"type": ev.type, "summary": _preview(payload, 400)},
        ))

    return spans


def _event_ts(payload: dict[str, Any], ev: AgentRunEvent) -> datetime | None:
    """事件自带的 ts 优先 —— 它是引擎那侧的时刻，比落库时间更接近真相。"""
    raw = payload.get("ts")
    if isinstance(raw, str):
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            pass
    return ev.ts


def _absorb_delta(
    ev_type: str,
    payload: dict[str, Any],
    ts: datetime | None,
    text_spans: dict[str, TraceSpan],
    spans: list[TraceSpan],
) -> None:
    """把逐 token 的片段并进同一个 span。"""
    if ev_type == "tool.args_delta":
        # 参数分片的最终形态由 tool.invoked / tool.completed 表达，这里只需忽略。
        return
    key = "thinking" if ev_type == "thinking.delta" else "message"
    span = text_spans.get(key)
    if span is None:
        span = TraceSpan(
            id=f"{key}-{len(spans)}",
            kind=key,
            title="思考过程" if key == "thinking" else "助手消息",
            status="ok",
            started_at=ts,
            detail={"text": "", "delta_count": 0},
        )
        text_spans[key] = span
        spans.append(span)
    delta = payload.get("delta") or payload.get("text") or ""
    if isinstance(delta, str):
        span.detail["text"] += delta
    span.detail["delta_count"] += 1


_EVENT_TITLES = {
    "run.started": "轮次开始",
    "run.completed": "轮次结束",
    "run.error": "轮次出错",
    "run.aborted": "轮次中断",
    "run.paused": "轮次暂停",
    "run.resumed": "轮次恢复",
    "plan.created": "生成计划",
    "plan.updated": "更新计划",
    "step.started": "步骤开始",
    "step.completed": "步骤完成",
    "approval.required": "等待审批",
    "approval.resolved": "审批完成",
    "artifact.created": "产出交付物",
    "citation.added": "引用来源",
    "task.created": "创建任务",
    "task.updated": "更新任务",
    "agent.handoff": "移交其他智能体",
}


def _event_title(ev_type: str, payload: dict[str, Any]) -> str:
    base = _EVENT_TITLES.get(ev_type, ev_type)
    for key in ("title", "name", "message", "reason"):
        if payload.get(key):
            return f"{base}: {_preview(payload[key], 120)}"
    return base


def _llm_span(call: LlmUsageLog, attribution: str) -> TraceSpan:
    failed = call.status_code is not None and call.status_code >= 400
    return TraceSpan(
        id=f"llm-{call.id}",
        kind="llm",
        title=f"{call.model or call.provider or '模型调用'}",
        status="error" if (failed or call.error_message) else "ok",
        started_at=call.created_at,
        duration_ms=call.latency_ms,
        detail={
            "call_id": call.id,
            "provider": call.provider,
            "model": call.model,
            "status_code": call.status_code,
            "is_stream": call.is_stream,
            "prompt_tokens": call.prompt_tokens,
            "completion_tokens": call.completion_tokens,
            "total_tokens": call.total_tokens,
            "error_message": call.error_message,
            "body_truncated": call.body_truncated,
            "engine_trace_id": call.engine_trace_id,
            # 这条是怎么归到这一轮的。推断出来的结论要标明是推断的 ——
            # 比给一个看起来确定的错答案有用。
            "attribution": attribution,
        },
    )


def _assign_calls_to_runs(
    runs: list[AgentRun], calls: list[tuple[LlmUsageLog, str]],
) -> tuple[dict[str, list[tuple[LlmUsageLog, str]]], list[tuple[LlmUsageLog, str]]]:
    """在会话内部，按轮次的时间区间给模型调用定位到具体那一轮。

    ``run_id`` 没有沿链路透传（引擎不知道平台的轮次概念），所以这里用时间划。
    关键在于**只在同一会话内部划**：同会话的轮次基本是串行的，边界清楚。

    入参的 attribution 是「这条属不属于本会话」的结论（见 ``_load_attributed_calls``），
    这里再降一级：落在多个轮次区间里的（自发轮次与用户轮次重叠）降成 ambiguous
    归给第一个；一个都落不进的进 orphan 列表，在页面上单列而不是硬塞进某一轮。
    """
    assigned: dict[str, list[tuple[LlmUsageLog, str]]] = {r.id: [] for r in runs}
    orphans: list[tuple[LlmUsageLog, str]] = []

    for call, attribution in calls:
        if call.created_at is None:
            orphans.append((call, attribution))
            continue
        matches = [r for r in runs if _covers(r, call.created_at)]
        if not matches:
            orphans.append((call, attribution))
            continue
        if len(matches) > 1:
            attribution = Attribution.AMBIGUOUS
        assigned[matches[0].id].append((call, attribution))

    return assigned, orphans


def _run_window(runs: list[AgentRun]) -> tuple[datetime, datetime] | None:
    """一批轮次覆盖的时间范围，用于把候选调用的查询范围收窄。"""
    starts = [r.started_at for r in runs if r.started_at]
    if not starts:
        return None
    ends = [
        (r.finished_at or datetime.now(r.started_at.tzinfo)) + _RUN_BOUNDARY_GRACE
        for r in runs if r.started_at
    ]
    return min(starts), max(ends)


def _covers(run: AgentRun, moment: datetime) -> bool:
    if run.started_at is None:
        return False
    end = (run.finished_at or datetime.now(run.started_at.tzinfo)) + _RUN_BOUNDARY_GRACE
    return run.started_at <= moment <= end


async def _load_attributed_calls(
    db: AsyncSession,
    sessions: list[WorkbenchSession],
    runs_by_session: dict[str, list[AgentRun]],
) -> dict[str, list[tuple[LlmUsageLog, str]]]:
    """把模型调用归到会话，并说明每条是怎么归过去的。

    两条路径，精确优先：

    1. **精确** —— 引擎带回了会话键，一一对应。dataagent 走这条（见
       ``SESSION_TRACE_ENGINES``）；没接入的引擎、以及跑旧镜像的实例落第 2 条。
    2. **推断** —— 拿 ``instance_id`` 加轮次的时间区间反推。同一实例同时只服务
       一路对话时这是准的；服务多路时谁都可能是它，标成 ambiguous 而不是
       挑一个看起来确定的答案。

    推断只认没有会话键的调用：带了键却对不上的，说明它属于别的会话，
    不能因为时间凑巧就抢过来。
    """
    result: dict[str, list[tuple[LlmUsageLog, str]]] = {s.id: [] for s in sessions}
    if not sessions:
        return result

    # ── 1. 精确归位 ──
    keys = [k for s in sessions for k in session_keys_for(s.id)]
    exact = (await db.execute(
        select(LlmUsageLog)
        .where(LlmUsageLog.session_key.in_(keys))
        .order_by(LlmUsageLog.created_at.asc())
    )).scalars().all()
    for call in exact:
        sid = session_id_from_key(call.session_key or "")
        if sid in result:
            result[sid].append((call, Attribution.EXACT))

    # ── 2. 推断归位 ──
    # 查询范围按「这批会话的轮次覆盖的时间段」收窄，避免把整张表拉回来。
    windows: dict[str, tuple[datetime, datetime]] = {}
    for s in sessions:
        window = _run_window(runs_by_session.get(s.id, []))
        if window and s.instance_id:
            windows[s.id] = window
    if not windows:
        return result

    instance_ids = {s.instance_id for s in sessions if s.instance_id and s.id in windows}
    earliest = min(w[0] for w in windows.values())
    latest = max(w[1] for w in windows.values())

    candidates = (await db.execute(
        select(LlmUsageLog).where(
            LlmUsageLog.instance_id.in_(instance_ids),
            LlmUsageLog.session_key.is_(None),
            LlmUsageLog.created_at >= earliest,
            LlmUsageLog.created_at <= latest,
        ).order_by(LlmUsageLog.created_at.asc())
    )).scalars().all()
    if not candidates:
        return result

    # 竞争判断要看**同一实例下所有会话**的轮次，不只是本页这几个 ——
    # 否则翻到第 2 页会得出与第 1 页不同的归属结论。
    rival_runs = await _load_runs_for_instances(db, instance_ids, earliest, latest)

    for call in candidates:
        if call.created_at is None:
            continue
        owners = {
            run.session_id for run in rival_runs.get(call.instance_id or "", [])
            if _covers(run, call.created_at)
        }
        mine = owners & set(windows.keys())
        if not mine:
            continue
        attribution = Attribution.INFERRED if len(owners) == 1 else Attribution.AMBIGUOUS
        for sid in mine:
            result[sid].append((call, attribution))

    for sid in result:
        result[sid].sort(key=lambda pair: (pair[0].created_at is None, pair[0].created_at))
    return result


async def _load_runs_for_instances(
    db: AsyncSession, instance_ids: set[str], start: datetime, end: datetime,
) -> dict[str, list[AgentRun]]:
    """某段时间内这些实例跑过的全部轮次，按实例分组。用于推断归位的竞争判断。"""
    if not instance_ids:
        return {}
    rows = (await db.execute(
        select(AgentRun).where(
            AgentRun.instance_id.in_(instance_ids),
            AgentRun.deleted_at.is_(None),
            AgentRun.started_at <= end,
        )
    )).scalars().all()
    grouped: dict[str, list[AgentRun]] = {}
    for run in rows:
        if run.finished_at is not None and run.finished_at < start - _RUN_BOUNDARY_GRACE:
            continue
        grouped.setdefault(run.instance_id or "", []).append(run)
    return grouped


def _call_failed(call: LlmUsageLog) -> bool:
    return bool(call.error_message) or (call.status_code is not None and call.status_code >= 400)


async def list_trace_sessions(
    db: AsyncSession,
    *,
    page: int = 1,
    page_size: int = 20,
    keyword: str | None = None,
    user_id: str | None = None,
    instance_id: str | None = None,
    failed_only: bool = False,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
) -> dict[str, Any]:
    """会话级列表：一行一个会话，带调用次数、失败数、耗时与 token 汇总。"""
    query = select(WorkbenchSession).where(WorkbenchSession.deleted_at.is_(None))
    if keyword:
        like = f"%{keyword}%"
        query = query.where(or_(
            WorkbenchSession.title.ilike(like),
            WorkbenchSession.id.ilike(like),
        ))
    if user_id:
        query = query.where(WorkbenchSession.user_id == user_id)
    if instance_id:
        query = query.where(WorkbenchSession.instance_id == instance_id)
    if start_at:
        query = query.where(WorkbenchSession.created_at >= start_at)
    if end_at:
        query = query.where(WorkbenchSession.created_at <= end_at)

    total = (await db.execute(
        select(func.count()).select_from(query.subquery())
    )).scalar() or 0

    rows = (await db.execute(
        query.order_by(WorkbenchSession.created_at.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()

    session_ids = [s.id for s in rows]
    runs_by_session = await _load_runs_for_sessions(db, session_ids)
    calls_by_session = await _load_attributed_calls(db, list(rows), runs_by_session)
    users, instances = await _load_labels(db, rows)

    items = []
    for s in rows:
        attributed = calls_by_session.get(s.id, [])
        calls = [c for c, _ in attributed]
        runs = runs_by_session.get(s.id, [])
        failed = sum(1 for c in calls if _call_failed(c))
        if failed_only and failed == 0:
            continue
        inst = instances.get(s.instance_id) if s.instance_id else None
        items.append({
            "session_id": s.id,
            "title": s.title,
            "kind": s.kind,
            "status": s.status,
            "user_id": s.user_id,
            "user_name": users.get(s.user_id).name if users.get(s.user_id) else None,
            "instance_id": s.instance_id,
            "instance_display_name": (
                (inst.agent_display_name or inst.name) if inst else None
            ),
            "runtime": inst.runtime if inst else None,
            "session_trace_supported": _trace_supported(inst),
            "run_count": len(runs),
            "api_calls": len(calls),
            # 这一行的调用有多少是推断出来的。列表上要能一眼看出哪些会话的数字
            # 需要打折看待，而不是等点进去才发现。
            "inferred_calls": sum(
                1 for _, a in attributed if a != Attribution.EXACT
            ),
            "failed_calls": failed,
            "total_duration_ms": sum(c.latency_ms or 0 for c in calls),
            "total_tokens": sum(c.total_tokens or 0 for c in calls),
            "models": sorted({c.model for c in calls if c.model}),
            "created_at": s.created_at.isoformat() if s.created_at else None,
            "last_message_at": s.last_message_at.isoformat() if s.last_message_at else None,
        })

    return {"items": items, "total": total, "page": page, "page_size": page_size}


def _trace_supported(inst: Instance | None) -> bool:
    """这个会话的模型调用是不是**精确**归位的。

    false 不代表没有调用，也不代表查不到 —— 只是那些调用靠 instance 加时间区间
    推断而来（见 `Attribution`）。这三件事在页面上长得一样，含义天差地别，
    所以要单独告诉前端。
    """
    if inst is None:
        return False
    return inst.runtime in SESSION_TRACE_ENGINES


async def _load_runs_for_sessions(
    db: AsyncSession, session_ids: list[str],
) -> dict[str, list[AgentRun]]:
    if not session_ids:
        return {}
    result = await db.execute(
        select(AgentRun)
        .where(AgentRun.session_id.in_(session_ids), AgentRun.deleted_at.is_(None))
        .order_by(AgentRun.started_at.asc())
    )
    grouped: dict[str, list[AgentRun]] = {}
    for run in result.scalars().all():
        grouped.setdefault(run.session_id, []).append(run)
    return grouped


async def _load_labels(
    db: AsyncSession, sessions: list[WorkbenchSession],
) -> tuple[dict[str, User], dict[str, Instance]]:
    user_ids = {s.user_id for s in sessions if s.user_id}
    inst_ids = {s.instance_id for s in sessions if s.instance_id}
    users: dict[str, User] = {}
    instances: dict[str, Instance] = {}
    if user_ids:
        rows = (await db.execute(select(User).where(User.id.in_(user_ids)))).scalars().all()
        users = {u.id: u for u in rows}
    if inst_ids:
        rows = (await db.execute(
            select(Instance).where(Instance.id.in_(inst_ids))
        )).scalars().all()
        instances = {i.id: i for i in rows}
    return users, instances


async def get_trace_stats(db: AsyncSession) -> dict[str, Any]:
    """顶部汇总。口径是全量，不跟随列表的筛选条件。"""
    session_count = (await db.execute(
        select(func.count()).select_from(WorkbenchSession)
        .where(WorkbenchSession.deleted_at.is_(None))
    )).scalar() or 0
    api_calls = (await db.execute(select(func.count()).select_from(LlmUsageLog))).scalar() or 0
    failed_calls = (await db.execute(
        select(func.count()).select_from(LlmUsageLog).where(or_(
            LlmUsageLog.status_code >= 400,
            LlmUsageLog.error_message.is_not(None),
        ))
    )).scalar() or 0
    models = (await db.execute(
        select(func.count(func.distinct(LlmUsageLog.model)))
        .where(LlmUsageLog.model.is_not(None))
    )).scalar() or 0
    # 带了会话键的调用数 —— 「审计精度」的直接指标。没接入透传的引擎、以及还跑在
    # 接入之前镜像上的实例，调用都不算在这里，它们靠 instance 加时间区间推断。
    exact = (await db.execute(
        select(func.count()).select_from(LlmUsageLog)
        .where(LlmUsageLog.session_key.is_not(None))
    )).scalar() or 0
    # 会话键与实例都没有：推断也无从下手，只能算到平台账上（平台自身的推理
    # 本来就没有会话）。这个数天然不为 0，不是缺陷。
    unattributable = (await db.execute(
        select(func.count()).select_from(LlmUsageLog).where(
            LlmUsageLog.session_key.is_(None),
            LlmUsageLog.instance_id.is_(None),
        )
    )).scalar() or 0

    return {
        "sessions": session_count,
        "api_calls": api_calls,
        "failed_calls": failed_calls,
        "models": models,
        "exact_calls": exact,
        "unattributable_calls": unattributable,
    }


async def build_session_trace(db: AsyncSession, session: WorkbenchSession) -> dict[str, Any]:
    """一个会话的完整 trace：轮次 + 每轮的 span 列表。"""
    runs = (await db.execute(
        select(AgentRun)
        .where(AgentRun.session_id == session.id, AgentRun.deleted_at.is_(None))
        .order_by(AgentRun.started_at.asc())
    )).scalars().all()

    calls = (await _load_attributed_calls(
        db, [session], {session.id: list(runs)},
    )).get(session.id, [])
    assigned, orphans = _assign_calls_to_runs(list(runs), calls)

    events_by_run = await _load_events(db, [r.id for r in runs])

    run_payloads = []
    for idx, run in enumerate(runs, start=1):
        spans = _build_run_spans(events_by_run.get(run.id, []))
        spans.extend(_llm_span(c, attribution) for c, attribution in assigned.get(run.id, []))
        # 事件与调用来自两个数据源，各自有序，合到一起要重新按时间排。
        # 没有时间戳的排在最后，而不是被当成 1970 年顶到最前面。
        spans.sort(key=lambda s: (s.started_at is None, s.started_at or datetime.max))

        run_calls = [c for c, _ in assigned.get(run.id, [])]
        run_payloads.append({
            "run_id": run.id,
            "index": idx,
            "goal": run.goal,
            "trigger": run.trigger,
            "status": run.status,
            "stop_reason": run.stop_reason,
            "model": run.model,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "api_calls": len(run_calls),
            "failed_calls": sum(1 for c in run_calls if _call_failed(c)),
            "tokens": {
                "input": run.usage_input_tokens,
                "output": run.usage_output_tokens,
                "cached": run.usage_cached_tokens,
            },
            "spans": [s.to_dict() for s in spans],
        })

    instance = None
    if session.instance_id:
        instance = (await db.execute(
            select(Instance).where(Instance.id == session.instance_id)
        )).scalar_one_or_none()

    return {
        "session_id": session.id,
        "title": session.title,
        "kind": session.kind,
        "runtime": instance.runtime if instance else None,
        "session_trace_supported": _trace_supported(instance),
        "runs": run_payloads,
        # 归不进任何一轮的调用。多半是轮次早已收尾而调用姗姗来迟 ——
        # 摆在外面，不硬塞进某一轮制造假的因果。
        "unassigned_calls": [_llm_span(c, a).to_dict() for c, a in orphans],
    }


async def _load_events(
    db: AsyncSession, run_ids: list[str],
) -> dict[str, list[AgentRunEvent]]:
    if not run_ids:
        return {}
    result = await db.execute(
        select(AgentRunEvent)
        .where(AgentRunEvent.run_id.in_(run_ids))
        .order_by(AgentRunEvent.run_id, AgentRunEvent.event_id.asc())
    )
    grouped: dict[str, list[AgentRunEvent]] = {}
    for ev in result.scalars().all():
        grouped.setdefault(ev.run_id, []).append(ev)
    return grouped


async def get_llm_call_detail(db: AsyncSession, call_id: str) -> dict[str, Any] | None:
    """单次模型调用的详情，含脱敏截断后的请求与响应原文。"""
    call = (await db.execute(
        select(LlmUsageLog).where(LlmUsageLog.id == call_id)
    )).scalar_one_or_none()
    if call is None:
        return None
    return {
        "call_id": call.id,
        "session_key": call.session_key,
        "engine_trace_id": call.engine_trace_id,
        "provider": call.provider,
        "model": call.model,
        "request_path": call.request_path,
        "is_stream": call.is_stream,
        "status_code": call.status_code,
        "latency_ms": call.latency_ms,
        "error_message": call.error_message,
        "prompt_tokens": call.prompt_tokens,
        "completion_tokens": call.completion_tokens,
        "total_tokens": call.total_tokens,
        "created_at": call.created_at.isoformat() if call.created_at else None,
        "request_body": call.request_body,
        "response_body": call.response_body,
        "request_body_sha256": call.request_body_sha256,
        "response_body_sha256": call.response_body_sha256,
        # 原文过了保留期会被清空但指纹留着，两者要分开表达：
        # 「当时没存」和「存过已清理」在排查时是不同的结论。
        "body_truncated": call.body_truncated,
        "body_purged": bool(call.request_body_sha256 and call.request_body is None),
    }


async def get_span_detail(
    db: AsyncSession, run_id: str, span_id: str,
) -> dict[str, Any] | None:
    """事件类 span 的完整负载 —— 列表里给的是摘要，这里给原样的 payload。"""
    events = (await db.execute(
        select(AgentRunEvent).where(AgentRunEvent.run_id == run_id)
        .order_by(AgentRunEvent.event_id.asc())
    )).scalars().all()

    if span_id.startswith("ev-"):
        target = span_id[3:]
        for ev in events:
            if str(ev.event_id) == target:
                return {"span_id": span_id, "type": ev.type, "payload": ev.payload,
                        "ts": ev.ts.isoformat() if ev.ts else None}
        return None

    if span_id.startswith("tool-"):
        call_id = span_id[5:]
        payloads = [
            ev.payload for ev in events
            if isinstance(ev.payload, dict)
            and str(ev.payload.get("call_id") or "") == call_id
        ]
        if not payloads:
            return None
        return {"span_id": span_id, "type": "tool", "payload": payloads}

    return None
