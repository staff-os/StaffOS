from datetime import datetime, timezone

from pydantic import TypeAdapter

from app.schemas.agent_event import (
    AgentEvent,
    PlanCreatedEvent,
    PlanStep,
    RunCompletedEvent,
    StepStatus,
    TokenUsage,
    ToolInvokedEvent,
    ToolSource,
)

ADAPTER = TypeAdapter(AgentEvent)


def _ts():
    return datetime(2026, 5, 25, 14, 2, 0, tzinfo=timezone.utc)


def test_plan_created_roundtrip():
    ev = PlanCreatedEvent(
        event_id=1, run_id="run_1", ts=_ts(),
        steps=[PlanStep(id="s1", title="读取数据", status=StepStatus.PENDING)],
    )
    payload = ev.model_dump(mode="json")
    assert payload["type"] == "plan.created"
    parsed = ADAPTER.validate_python(payload)
    assert isinstance(parsed, PlanCreatedEvent)
    assert parsed.steps[0].id == "s1"


def test_tool_invoked_uses_discriminator():
    payload = {
        "type": "tool.invoked", "event_id": 2, "run_id": "run_1",
        "ts": _ts().isoformat(),
        "call_id": "c1", "name": "sql.query",
        "source": "builtin", "args": {"sql": "SELECT 1"},
    }
    parsed = ADAPTER.validate_python(payload)
    assert isinstance(parsed, ToolInvokedEvent)
    assert parsed.source is ToolSource.BUILTIN


def test_run_completed_carries_usage():
    ev = RunCompletedEvent(
        event_id=99, run_id="run_1", ts=_ts(),
        usage=TokenUsage(input_tokens=10, output_tokens=20),
        final_summary="done",
    )
    assert ev.usage.output_tokens == 20


def test_run_paused_resumed_in_union():
    from app.schemas.agent_event import RunPausedEvent, RunResumedEvent
    paused = ADAPTER.validate_python({
        "type": "run.paused", "event_id": 10, "run_id": "run_1",
        "ts": _ts().isoformat(), "reason": "user requested",
    })
    assert isinstance(paused, RunPausedEvent)
    resumed = ADAPTER.validate_python({
        "type": "run.resumed", "event_id": 11, "run_id": "run_1",
        "ts": _ts().isoformat(),
    })
    assert isinstance(resumed, RunResumedEvent)
