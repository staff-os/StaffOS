"""Agent Trace 的归并规则：span 配对、轮次归属、会话键换算。

全是纯函数，不碰库 —— 这几条规则一旦悄悄改掉，审计给出的因果关系就是错的，
而错的因果比没有更难发现，所以单独钉住。
"""

from datetime import datetime, timedelta, timezone

from app.models.agent_run import AgentRun
from app.models.agent_run_event import AgentRunEvent
from app.models.llm_usage_log import LlmUsageLog
from app.services.agent_trace_service import (
    Attribution,
    _assign_calls_to_runs,
    _build_run_spans,
    session_id_from_key,
    session_keys_for,
)

T0 = datetime(2026, 9, 10, 10, 0, 0, tzinfo=timezone.utc)


def _event(event_id: int, type_: str, payload: dict) -> AgentRunEvent:
    ev = AgentRunEvent(run_id="run-1", event_id=event_id, type=type_, payload=payload)
    ev.ts = T0 + timedelta(seconds=event_id)
    return ev


def _run(run_id: str, start_offset: int, end_offset: int | None) -> AgentRun:
    run = AgentRun(id=run_id, session_id="sess-1", user_id="u-1")
    run.started_at = T0 + timedelta(seconds=start_offset)
    run.finished_at = T0 + timedelta(seconds=end_offset) if end_offset is not None else None
    return run


def _call(call_id: str, offset: int, attribution: str = Attribution.EXACT):
    call = LlmUsageLog(id=call_id, provider="openai", model="gpt-x")
    call.created_at = T0 + timedelta(seconds=offset)
    return (call, attribution)


# ── span 配对 ────────────────────────────────────────────────


def test_tool_invoked_and_completed_merge_into_one_span():
    spans = _build_run_spans([
        _event(1, "tool.invoked", {"call_id": "c1", "name": "Bash",
                                   "args": {"command": "ls -la"}}),
        _event(2, "tool.completed", {"call_id": "c1", "ok": True,
                                     "result": "total 4", "latency_ms": 120}),
    ])

    assert len(spans) == 1
    span = spans[0]
    assert span.kind == "tool"
    assert span.status == "ok"
    assert span.duration_ms == 120
    # shell 命令要直接出现在标题上，列表扫一眼就知道执行了什么。
    assert "ls -la" in span.title


def test_unpaired_invoked_stays_running_not_dropped():
    """只有 invoked 没有 completed = 执行断在这里，往往正是要查的那一步。"""
    spans = _build_run_spans([
        _event(1, "tool.invoked", {"call_id": "c1", "name": "Bash",
                                   "args": {"command": "sleep 999"}}),
    ])

    assert len(spans) == 1
    assert spans[0].status == "running"


def test_orphan_completed_is_kept_as_its_own_span():
    """配不上 invoked（丢帧、引擎重启）也要留痕，不能静默吞掉。"""
    spans = _build_run_spans([
        _event(1, "tool.completed", {"call_id": "ghost", "ok": False, "error": "boom"}),
    ])

    assert len(spans) == 1
    assert spans[0].status == "error"
    assert spans[0].detail["error"] == "boom"


def test_failed_tool_span_is_marked_error():
    spans = _build_run_spans([
        _event(1, "tool.invoked", {"call_id": "c1", "name": "Bash", "args": {}}),
        _event(2, "tool.completed", {"call_id": "c1", "ok": False, "error": "exit 1"}),
    ])

    assert spans[0].status == "error"


def test_deltas_collapse_into_one_message_span():
    """逐 token 事件一轮上千条，展开没人看得完 —— 并成一条并记住片数。"""
    spans = _build_run_spans([
        _event(1, "message.delta", {"delta": "你"}),
        _event(2, "message.delta", {"delta": "好"}),
        _event(3, "message.delta", {"delta": "呀"}),
    ])

    assert len(spans) == 1
    assert spans[0].detail["text"] == "你好呀"
    assert spans[0].detail["delta_count"] == 3


def test_thinking_and_message_deltas_do_not_mix():
    spans = _build_run_spans([
        _event(1, "thinking.delta", {"delta": "想一下"}),
        _event(2, "message.delta", {"delta": "答案"}),
    ])

    kinds = {s.kind: s.detail["text"] for s in spans}
    assert kinds["thinking"] == "想一下"
    assert kinds["message"] == "答案"


def test_run_error_event_is_marked_error():
    spans = _build_run_spans([_event(1, "run.error", {"message": "上游 502"})])

    assert spans[0].status == "error"
    assert "上游 502" in spans[0].title


# ── 轮次归属 ──────────────────────────────────────────────────


def test_call_lands_in_the_run_that_was_active():
    runs = [_run("r1", 0, 10), _run("r2", 20, 30)]
    assigned, orphans = _assign_calls_to_runs(runs, [_call("c1", 5), _call("c2", 25)])

    assert [c.id for c, _ in assigned["r1"]] == ["c1"]
    assert [c.id for c, _ in assigned["r2"]] == ["c2"]
    assert orphans == []


def test_call_just_after_run_end_still_lands_inside():
    """记账在响应结束后的 finally 里，落库比轮次收尾晚一点是常态。"""
    runs = [_run("r1", 0, 10)]
    assigned, orphans = _assign_calls_to_runs(runs, [_call("c1", 13)])

    assert [c.id for c, _ in assigned["r1"]] == ["c1"]
    assert orphans == []


def test_overlapping_runs_mark_the_call_ambiguous():
    """自发轮次可能与用户轮次重叠 —— 标出存疑，不假装知道是哪一轮。"""
    runs = [_run("r1", 0, 30), _run("r2", 10, 20)]
    assigned, _ = _assign_calls_to_runs(runs, [_call("c1", 15)])

    (_, attribution), = assigned["r1"]
    assert attribution == Attribution.AMBIGUOUS


def test_exact_attribution_survives_a_clean_assignment():
    """带会话键的调用落进唯一一轮时不该被降级成推断。"""
    runs = [_run("r1", 0, 10)]
    assigned, _ = _assign_calls_to_runs(runs, [_call("c1", 5)])

    (_, attribution), = assigned["r1"]
    assert attribution == Attribution.EXACT


def test_inferred_attribution_is_not_upgraded():
    """推断来的调用即使干净落进一轮，也仍然是推断 —— 不能升级成精确。"""
    runs = [_run("r1", 0, 10)]
    assigned, _ = _assign_calls_to_runs(
        runs, [_call("c1", 5, Attribution.INFERRED)],
    )

    (_, attribution), = assigned["r1"]
    assert attribution == Attribution.INFERRED


def test_call_outside_every_run_becomes_orphan():
    """归不进任何一轮的摆在外面，不硬塞进某一轮制造假的因果。"""
    runs = [_run("r1", 0, 10)]
    assigned, orphans = _assign_calls_to_runs(runs, [_call("c1", 100)])

    assert assigned["r1"] == []
    assert [c.id for c, _ in orphans] == ["c1"]


def test_unfinished_run_still_accepts_calls():
    runs = [_run("r1", 0, None)]
    assigned, orphans = _assign_calls_to_runs(runs, [_call("c1", 5)])

    assert [c.id for c, _ in assigned["r1"]] == ["c1"]
    assert orphans == []


# ── 会话键换算 ────────────────────────────────────────────────


def test_session_keys_cover_both_shapes():
    """调度链路的键带 dispatch- 前缀，只查一种会整体漏掉那批会话。"""
    assert session_keys_for("abc") == ["abc", "dispatch-abc"]


def test_session_id_from_key_strips_dispatch_prefix():
    assert session_id_from_key("dispatch-abc") == "abc"
    assert session_id_from_key("abc") == "abc"
