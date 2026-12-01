"""审计原文的保留期清理。

要守住的是清理的**边界**：过期清掉的必须只有原文，记录本身（token、耗时、
状态码、sha256）一条都不能少。清过头就等于把审计数据删了，而这种损失
在事后是补不回来的。
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_run import AgentRun
from app.models.agent_run_event import AgentRunEvent
from app.models.llm_usage_log import LlmUsageLog
from app.models.workbench_session import WorkbenchSession
from app.services.trace_retention import purge_delta_events, purge_llm_bodies

NOW = datetime.now(timezone.utc)
CUTOFF = NOW - timedelta(days=30)


async def _add_call(db: AsyncSession, *, age_days: int, body: str | None = "payload") -> str:
    call = LlmUsageLog(
        id=str(uuid.uuid4()), provider="openai", model="gpt-x",
        prompt_tokens=100, completion_tokens=50, total_tokens=150,
        status_code=200, latency_ms=1200,
        request_body=body, response_body=body,
        request_body_sha256="a" * 64, response_body_sha256="b" * 64,
    )
    call.created_at = NOW - timedelta(days=age_days)
    db.add(call)
    await db.commit()
    return call.id


@pytest.mark.asyncio
async def test_expired_body_is_cleared_but_record_survives(db_session: AsyncSession):
    call_id = await _add_call(db_session, age_days=60)

    cleared = await purge_llm_bodies(db_session, CUTOFF)
    await db_session.commit()

    assert cleared == 1
    row = (await db_session.execute(
        select(LlmUsageLog).where(LlmUsageLog.id == call_id)
    )).scalar_one()
    assert row.request_body is None
    assert row.response_body is None
    # 清掉的是内容，不是记录 —— 这些必须原封不动。
    assert row.total_tokens == 150
    assert row.latency_ms == 1200
    assert row.status_code == 200
    # 指纹留着，事后拿到别处的副本还能核对是不是同一份。
    assert row.request_body_sha256 == "a" * 64


@pytest.mark.asyncio
async def test_fresh_body_is_untouched(db_session: AsyncSession):
    call_id = await _add_call(db_session, age_days=1)

    await purge_llm_bodies(db_session, CUTOFF)
    await db_session.commit()

    row = (await db_session.execute(
        select(LlmUsageLog).where(LlmUsageLog.id == call_id)
    )).scalar_one()
    assert row.request_body == "payload"


@pytest.mark.asyncio
async def test_second_run_is_a_noop(db_session: AsyncSession):
    """已经清干净的历史行不该被反复重写 —— 每 6 小时全表更新一遍是白烧 IO。"""
    await _add_call(db_session, age_days=60)

    first = await purge_llm_bodies(db_session, CUTOFF)
    await db_session.commit()
    second = await purge_llm_bodies(db_session, CUTOFF)
    await db_session.commit()

    assert first == 1
    assert second == 0


@pytest.mark.asyncio
async def test_only_delta_events_are_deleted(
    db_session: AsyncSession, test_user_fixture, test_workspace_fixture,
):
    session = WorkbenchSession(
        id=str(uuid.uuid4()), workspace_id=test_workspace_fixture.id,
        user_id=test_user_fixture.id, title="保留期验证",
    )
    db_session.add(session)
    await db_session.commit()

    run = AgentRun(id=str(uuid.uuid4()), session_id=session.id, user_id=test_user_fixture.id)
    db_session.add(run)
    await db_session.commit()

    old = NOW - timedelta(days=60)
    for event_id, type_ in enumerate(
        ["message.delta", "thinking.delta", "tool.args_delta", "tool.invoked", "run.completed"],
        start=1,
    ):
        ev = AgentRunEvent(run_id=run.id, event_id=event_id, type=type_, payload={})
        ev.ts = old
        db_session.add(ev)
    await db_session.commit()

    deleted = await purge_delta_events(db_session, CUTOFF)
    await db_session.commit()

    assert deleted == 3
    remaining = (await db_session.execute(
        select(AgentRunEvent.type).where(AgentRunEvent.run_id == run.id)
    )).scalars().all()
    # 工具调用与轮次收尾是审计的主干，多久都不能清。
    assert sorted(remaining) == ["run.completed", "tool.invoked"]
