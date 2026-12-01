import json

import pytest
from sqlalchemy import select

from app.models.agent_run import AgentRun
from app.models.agent_run_event import AgentRunEvent
from app.schemas.agent_event import PlanStep, StepStatus, StopReason, ToolSource
from app.services.agent_event_emitter import AgentEventEmitter


@pytest.mark.asyncio
async def test_emitter_persists_and_encodes(db_session, workbench_session_fixture):
    emitter = AgentEventEmitter(
        db=db_session,
        session_id=workbench_session_fixture.id,
        user_id=workbench_session_fixture.user_id,
        instance_id=workbench_session_fixture.instance_id,
        model="opus-4.7",
        goal="test",
    )
    await emitter.start()

    sse = await emitter.plan_created([
        PlanStep(id="s1", title="step1", status=StepStatus.PENDING),
    ])
    assert sse.startswith("id: ")
    assert "event: agent" in sse
    data_line = next(line for line in sse.splitlines() if line.startswith("data: "))
    payload = json.loads(data_line[len("data: "):])
    assert payload["type"] == "plan.created"
    assert payload["event_id"] == 2  # 1=run.started, 2=plan.created

    # Persisted
    rows = (await db_session.execute(
        select(AgentRunEvent).where(AgentRunEvent.run_id == emitter.run_id)
        .order_by(AgentRunEvent.event_id)
    )).scalars().all()
    assert [r.type for r in rows] == ["run.started", "plan.created"]

    # Run row has last_event_id updated
    run = (await db_session.execute(
        select(AgentRun).where(AgentRun.id == emitter.run_id)
    )).scalar_one()
    assert run.last_event_id == 2


@pytest.mark.asyncio
async def test_tool_invoked_then_completed(db_session, workbench_session_fixture):
    emitter = AgentEventEmitter(
        db=db_session,
        session_id=workbench_session_fixture.id,
        user_id=workbench_session_fixture.user_id,
        instance_id=workbench_session_fixture.instance_id,
        model="opus-4.7", goal="test",
    )
    await emitter.start()
    await emitter.tool_invoked(call_id="c1", name="sql.query",
                               source=ToolSource.BUILTIN, args={"sql": "1"})
    await emitter.tool_completed(call_id="c1", ok=True,
                                  result={"rows": 3}, latency_ms=123)
    await emitter.run_completed(input_tokens=10, output_tokens=20)

    rows = (await db_session.execute(
        select(AgentRunEvent).where(AgentRunEvent.run_id == emitter.run_id)
        .order_by(AgentRunEvent.event_id)
    )).scalars().all()
    assert [r.type for r in rows] == [
        "run.started", "tool.invoked", "tool.completed", "run.completed",
    ]
    assert rows[-1].payload["usage"]["output_tokens"] == 20


@pytest.mark.asyncio
async def test_emitter_emits_paused_and_resumed(db_session, workbench_session_fixture):
    emitter = AgentEventEmitter(
        db=db_session, session_id=workbench_session_fixture.id,
        user_id=workbench_session_fixture.user_id,
        instance_id=workbench_session_fixture.instance_id,
        model="opus-4.7", goal="t",
    )
    await emitter.start()
    sse_pause = await emitter.run_paused(reason="user")
    sse_resume = await emitter.run_resumed()
    assert '"type":"run.paused"' in sse_pause
    assert '"type":"run.resumed"' in sse_resume


@pytest.mark.asyncio
async def test_registry_lifecycle(db_session, workbench_session_fixture):
    from app.services.agent_run_registry import agent_run_registry

    emitter = AgentEventEmitter(
        db=db_session, session_id=workbench_session_fixture.id,
        user_id=workbench_session_fixture.user_id,
        instance_id=workbench_session_fixture.instance_id,
        model="m", goal="t",
    )
    await emitter.start()
    assert agent_run_registry.cancel_event(emitter.run_id) is not None
    await emitter.run_completed(input_tokens=1, output_tokens=2)
    assert agent_run_registry.cancel_event(emitter.run_id) is None


# ── stop_reason ────────────────────────────────────────────────────
#
# ``status=completed`` 有两种终点：答完了、停下来等用户（调度反问与组队方案卡）。
# 前端据此决定收起进度区还是把输入口顶到眼前，两者混在一个 completed 里就区分不了。


@pytest.mark.asyncio
async def test_run_completed_defaults_to_end_turn(db_session, workbench_session_fixture):
    emitter = AgentEventEmitter(
        db=db_session, session_id=workbench_session_fixture.id,
        user_id=workbench_session_fixture.user_id,
        instance_id=workbench_session_fixture.instance_id,
        model="m", goal="t",
    )
    await emitter.start()
    await emitter.run_completed(input_tokens=1, output_tokens=2)

    rows = (await db_session.execute(
        select(AgentRunEvent).where(AgentRunEvent.run_id == emitter.run_id)
        .order_by(AgentRunEvent.event_id)
    )).scalars().all()
    assert rows[-1].payload["stop_reason"] == "end_turn"

    run = (await db_session.execute(
        select(AgentRun).where(AgentRun.id == emitter.run_id)
    )).scalar_one()
    assert run.stop_reason == "end_turn"


@pytest.mark.asyncio
async def test_run_completed_records_requires_action(db_session, workbench_session_fixture):
    """调度停在反问/方案卡上：run 收尾了，但停的原因是等用户。"""
    emitter = AgentEventEmitter(
        db=db_session, session_id=workbench_session_fixture.id,
        user_id=workbench_session_fixture.user_id,
        instance_id=workbench_session_fixture.instance_id,
        model="m", goal="t",
    )
    await emitter.start()
    await emitter.run_completed(
        input_tokens=0, output_tokens=0,
        stop_reason=StopReason.REQUIRES_ACTION,
    )

    rows = (await db_session.execute(
        select(AgentRunEvent).where(AgentRunEvent.run_id == emitter.run_id)
        .order_by(AgentRunEvent.event_id)
    )).scalars().all()
    assert rows[-1].payload["stop_reason"] == "requires_action"

    run = (await db_session.execute(
        select(AgentRun).where(AgentRun.id == emitter.run_id)
    )).scalar_one()
    assert run.status == "completed"
    assert run.stop_reason == "requires_action"


@pytest.mark.asyncio
async def test_failed_run_has_no_stop_reason(db_session, workbench_session_fixture):
    """失败与中断的原因由 status 表达，stop_reason 留空，避免两处各说一套。"""
    emitter = AgentEventEmitter(
        db=db_session, session_id=workbench_session_fixture.id,
        user_id=workbench_session_fixture.user_id,
        instance_id=workbench_session_fixture.instance_id,
        model="m", goal="t",
    )
    await emitter.start()
    await emitter.run_error("boom")

    run = (await db_session.execute(
        select(AgentRun).where(AgentRun.id == emitter.run_id)
    )).scalar_one()
    assert run.status == "failed"
    assert run.stop_reason is None


@pytest.mark.asyncio
async def test_failed_run_records_usage(db_session, workbench_session_fixture):
    """失败的轮次一样烧了 token，不记的话反复失败就能绕过预算上限。"""
    emitter = AgentEventEmitter(
        db=db_session, session_id=workbench_session_fixture.id,
        user_id=workbench_session_fixture.user_id,
        instance_id=workbench_session_fixture.instance_id,
        model="m", goal="t",
    )
    await emitter.start()
    await emitter.run_error(
        "模型调用失败", input_tokens=900, output_tokens=12, cached_tokens=64,
    )

    run = (await db_session.execute(
        select(AgentRun).where(AgentRun.id == emitter.run_id)
    )).scalar_one()
    assert run.status == "failed"
    assert (run.usage_input_tokens, run.usage_output_tokens) == (900, 12)
    assert run.usage_cached_tokens == 64


@pytest.mark.asyncio
async def test_failed_run_without_usage_records_zero(
    db_session, workbench_session_fixture,
):
    """隧道断连、实例重启这类收尾本来就没有用量可带，按 0 记。"""
    emitter = AgentEventEmitter(
        db=db_session, session_id=workbench_session_fixture.id,
        user_id=workbench_session_fixture.user_id,
        instance_id=workbench_session_fixture.instance_id,
        model="m", goal="t",
    )
    await emitter.start()
    await emitter.run_error("实例正在重启，本轮已中断")

    run = (await db_session.execute(
        select(AgentRun).where(AgentRun.id == emitter.run_id)
    )).scalar_one()
    assert (run.usage_input_tokens, run.usage_output_tokens) == (0, 0)


def test_usage_from_payload_reads_the_three_fields():
    from app.services.agent_event_emitter import usage_from_payload

    assert usage_from_payload({
        "usage": {"input_tokens": 100, "output_tokens": 20, "cached_tokens": 4096},
    }) == (100, 20, 4096)


def test_usage_from_payload_tolerates_a_missing_usage():
    from app.services.agent_event_emitter import usage_from_payload

    assert usage_from_payload({}) == (0, 0, 0)
    assert usage_from_payload({"usage": None}) == (0, 0, 0)
    assert usage_from_payload({"error": "boom"}) == (0, 0, 0)


@pytest.mark.asyncio
async def test_resumed_run_completing_clears_stale_requires_action(
    db_session, workbench_session_fixture,
):
    """方案卡确认后接着跑，最终答完了要把 requires_action 覆盖掉。

    确认路径是在同一条 run 上 ``run_resumed`` 续跑（见 dispatch.orchestrator），
    不覆盖的话这条 run 会永远停在「等你操作」上。
    """
    emitter = AgentEventEmitter(
        db=db_session, session_id=workbench_session_fixture.id,
        user_id=workbench_session_fixture.user_id,
        instance_id=workbench_session_fixture.instance_id,
        model="m", goal="t",
    )
    await emitter.start()
    await emitter.run_completed(
        input_tokens=0, output_tokens=0, stop_reason=StopReason.REQUIRES_ACTION,
    )

    run = (await db_session.execute(
        select(AgentRun).where(AgentRun.id == emitter.run_id)
    )).scalar_one()
    resumed = await AgentEventEmitter.for_existing_run(db_session, run)
    await resumed.run_resumed()
    await resumed.run_completed(input_tokens=3, output_tokens=4)

    await db_session.refresh(run)
    assert run.stop_reason == "end_turn"


@pytest.mark.asyncio
async def test_run_completed_records_budget_reached(
    db_session, workbench_session_fixture,
):
    """撞了会话 token 上限中途收尾：已交付的部分保留，但不是「答完了」。"""
    emitter = AgentEventEmitter(
        db=db_session, session_id=workbench_session_fixture.id,
        user_id=workbench_session_fixture.user_id,
        instance_id=workbench_session_fixture.instance_id,
        model="m", goal="t",
    )
    await emitter.start()
    sse = await emitter.run_completed(
        input_tokens=10, output_tokens=5, stop_reason=StopReason.BUDGET_REACHED,
    )
    assert '"stop_reason":"budget_reached"' in sse.replace(" ", "")

    run = (await db_session.execute(
        select(AgentRun).where(AgentRun.id == emitter.run_id)
    )).scalar_one()
    assert run.status == "completed"
    assert run.stop_reason == "budget_reached"


@pytest.mark.asyncio
async def test_delta_events_batch_but_persist_all(db_session, workbench_session_fixture):
    """高频 delta 批量落库后仍完整、有序、event_id 连续，last_event_id 正确。"""
    emitter = AgentEventEmitter(
        db=db_session, session_id=workbench_session_fixture.id,
        user_id=workbench_session_fixture.user_id,
        instance_id=workbench_session_fixture.instance_id,
        model="m", goal="t",
    )
    await emitter.start()
    for i in range(5):
        await emitter.thinking_delta(f"think{i}")
        await emitter.message_delta(f"msg{i}")
    await emitter.run_completed(input_tokens=1, output_tokens=2)

    rows = (await db_session.execute(
        select(AgentRunEvent).where(AgentRunEvent.run_id == emitter.run_id)
        .order_by(AgentRunEvent.event_id)
    )).scalars().all()
    types = [r.type for r in rows]
    assert types[0] == "run.started"
    assert types[-1] == "run.completed"
    assert types.count("thinking.delta") == 5
    assert types.count("message.delta") == 5
    # event_id 连续，无空洞（批量落库不丢事件、不乱序）
    ids = [r.event_id for r in rows]
    assert ids == list(range(1, len(ids) + 1))

    run = (await db_session.execute(
        select(AgentRun).where(AgentRun.id == emitter.run_id)
    )).scalar_one()
    assert run.last_event_id == ids[-1]


# ── 接手已有 run 时的续号 ────────────────────────────────────────────
#
# ``agent_run_events`` 上有 uq_agent_run_events_run_event (run_id, event_id)，
# 续号错了就是流中途的 IntegrityError，用户看到的是断流。
#
# 出事的路径是编排停在建群方案卡上那一次：推荐组合表格是 delta 类事件（攒着发），
# 紧接着 ``run.state = awaiting_confirm`` 的那句 ``db.commit()`` 把它们一起落了库，
# 但 last_event_id 没跟着走。confirm 之后 resume 按 last_event_id + 1 续号，正好
# 撞在第一条 delta 上。
#
# 这几例用假 session 而不是 db_session：要摆的是「表里已有 11 号、字段还停在 6」
# 这种不一致状态，真库里反而不好造。


class _Result:
    def __init__(self, value):
        self._value = value

    def scalar(self):
        return self._value


class FakeSession:
    """够 emitter 用的假 AsyncSession。``max_event_id`` 冒充表里已落库的最大号。"""

    def __init__(self, max_event_id=None):
        self.runs: list[AgentRun] = []
        self.events: list[AgentRunEvent] = []
        self.commits = 0
        self.updates = 0
        self.max_event_id = max_event_id

    def add(self, obj):
        if isinstance(obj, AgentRun):
            self.runs.append(obj)
        elif isinstance(obj, AgentRunEvent):
            self.events.append(obj)

    async def commit(self):
        self.commits += 1

    async def execute(self, statement, *_args, **_kwargs):
        # 续号那次是 SELECT max(event_id)；其余是 UPDATE agent_runs
        if getattr(statement, "is_select", False):
            return _Result(self.max_event_id)
        self.updates += 1
        return _Result(None)


def _fake_run(*, run_id="run-1", last_event_id=0) -> AgentRun:
    return AgentRun(
        id=run_id, session_id="sess-1", user_id="u-1", instance_id=None,
        goal="做个方案", model="m", status="running", last_event_id=last_event_id,
    )


@pytest.mark.asyncio
async def test_resuming_skips_ids_already_persisted():
    """last_event_id 落后于表里的最大号时，续号要认表不认字段。"""
    db = FakeSession(max_event_id=11)
    emitter = await AgentEventEmitter.for_existing_run(db, _fake_run(last_event_id=6))

    await emitter.run_resumed()
    assert [e.event_id for e in db.events] == [12]


@pytest.mark.asyncio
async def test_resuming_falls_back_to_last_event_id():
    """一条事件都没落库时（理论上不该发生）不能从 1 重开，那会撞满整条流。"""
    db = FakeSession(max_event_id=None)
    emitter = await AgentEventEmitter.for_existing_run(db, _fake_run(last_event_id=6))

    await emitter.run_resumed()
    assert [e.event_id for e in db.events] == [7]


@pytest.mark.asyncio
async def test_flush_aligns_last_event_id_with_buffered_deltas():
    """flush 之后 last_event_id 必须覆盖攒着的 delta，否则接手方续号就会撞。"""
    db = FakeSession()
    emitter = AgentEventEmitter(
        db=db, session_id="sess-1", user_id="u-1", instance_id=None,
        model="m", goal="做个方案",
    )
    await emitter.start()
    updates_after_start = db.updates
    for chunk in ("推荐", "组合", "表格"):
        await emitter.message_delta(chunk)

    await emitter.flush()
    # flush 发了一次 UPDATE（值取最后一条 delta 的号），并把缓冲清空
    assert db.updates == updates_after_start + 1
    assert emitter._last_event_id == db.events[-1].event_id

    # 已经干净了就不该再空转一次 UPDATE + commit
    commits = db.commits
    await emitter.flush()
    assert db.commits == commits


def _emitter(session, db) -> AgentEventEmitter:
    return AgentEventEmitter(
        db=db, session_id=session.id, user_id=session.user_id,
        instance_id=session.instance_id, model="m", goal="t",
    )

# ── 轮次级进度（P1-A-2） ───────────────────────────────────
#
# tool.progress 必须挂在某张工具卡片上，而上下文压缩恰恰常发生在两次工具调用
# 之间——那时候没有卡片可挂，此前整条信息就丢了。


@pytest.mark.asyncio
async def test_run_progress_needs_no_tool_card(
    db_session, workbench_session_fixture,
):
    emitter = _emitter(workbench_session_fixture, db_session)
    await emitter.start()

    sse = await emitter.run_progress(message="正在压缩上下文…", phase="compacting")

    assert '"type":"run.progress"' in sse.replace(" ", "")
    assert "正在压缩上下文" in sse
    assert '"phase":"compacting"' in sse.replace(" ", "")


@pytest.mark.asyncio
async def test_run_progress_accepts_an_empty_message_as_a_clear(
    db_session, workbench_session_fixture,
):
    """空串是显式的「清掉」，不能在 schema 层被当成缺字段挡下来。"""
    emitter = _emitter(workbench_session_fixture, db_session)
    await emitter.start()

    sse = await emitter.run_progress(message="")

    assert '"message":""' in sse.replace(" ", "")
