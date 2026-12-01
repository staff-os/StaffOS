"""模型调用归到哪个会话，以及那个结论有多可信。

引擎不带会话键时，归位靠 `instance_id` + 轮次时间区间反推。推断在
「同一实例同时只服务一路对话」时是准的，服务多路时就不是了 —— 这组用例守的
就是那条线：**该标存疑的必须标出来，不能给一个看起来确定的错答案**。
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_run import AgentRun
from app.models.llm_usage_log import LlmUsageLog
from app.models.workbench_session import WorkbenchSession
from app.services.agent_trace_service import Attribution, _load_attributed_calls

T0 = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=1)


async def _session(db: AsyncSession, workspace, user, instance_id: str | None) -> WorkbenchSession:
    s = WorkbenchSession(
        id=str(uuid.uuid4()), workspace_id=workspace.id, user_id=user.id,
        title="归位验证", instance_id=instance_id,
    )
    db.add(s)
    await db.commit()
    return s


async def _run(
    db: AsyncSession, session: WorkbenchSession, user, instance_id: str | None,
    start: int, end: int,
) -> AgentRun:
    run = AgentRun(
        id=str(uuid.uuid4()), session_id=session.id, user_id=user.id,
        instance_id=instance_id,
    )
    run.started_at = T0 + timedelta(seconds=start)
    run.finished_at = T0 + timedelta(seconds=end)
    db.add(run)
    await db.commit()
    return run


async def _call(
    db: AsyncSession, *, at: int, instance_id: str | None = None,
    session_key: str | None = None,
) -> LlmUsageLog:
    call = LlmUsageLog(
        id=str(uuid.uuid4()), provider="openai", model="gpt-x",
        instance_id=instance_id, session_key=session_key,
    )
    call.created_at = T0 + timedelta(seconds=at)
    db.add(call)
    await db.commit()
    return call


@pytest.mark.asyncio
async def test_session_key_gives_exact_attribution(
    db_session: AsyncSession, test_user_fixture, test_workspace_fixture, test_instance_fixture,
):
    s = await _session(db_session, test_workspace_fixture, test_user_fixture, test_instance_fixture.id)
    runs = [await _run(db_session, s, test_user_fixture, test_instance_fixture.id, 0, 30)]
    await _call(db_session, at=10, instance_id=test_instance_fixture.id, session_key=s.id)

    result = await _load_attributed_calls(db_session, [s], {s.id: runs})

    assert [a for _, a in result[s.id]] == [Attribution.EXACT]


@pytest.mark.asyncio
async def test_sole_active_session_gets_inferred_attribution(
    db_session: AsyncSession, test_user_fixture, test_workspace_fixture, test_instance_fixture,
):
    """引擎没带会话键，但当时这个实例只有这一路在跑 —— 推断可信。"""
    s = await _session(db_session, test_workspace_fixture, test_user_fixture, test_instance_fixture.id)
    runs = [await _run(db_session, s, test_user_fixture, test_instance_fixture.id, 0, 30)]
    await _call(db_session, at=10, instance_id=test_instance_fixture.id)

    result = await _load_attributed_calls(db_session, [s], {s.id: runs})

    assert [a for _, a in result[s.id]] == [Attribution.INFERRED]


@pytest.mark.asyncio
async def test_two_sessions_on_one_instance_are_ambiguous(
    db_session: AsyncSession, test_user_fixture, test_workspace_fixture, test_instance_fixture,
):
    """同一实例同时服务两路对话，这条调用谁都可能是 —— 必须标存疑。"""
    inst_id = test_instance_fixture.id
    a = await _session(db_session, test_workspace_fixture, test_user_fixture, inst_id)
    b = await _session(db_session, test_workspace_fixture, test_user_fixture, inst_id)
    runs_a = [await _run(db_session, a, test_user_fixture, inst_id, 0, 30)]
    runs_b = [await _run(db_session, b, test_user_fixture, inst_id, 5, 25)]
    await _call(db_session, at=10, instance_id=inst_id)

    result = await _load_attributed_calls(db_session, [a, b], {a.id: runs_a, b.id: runs_b})

    assert [a_ for _, a_ in result[a.id]] == [Attribution.AMBIGUOUS]
    assert [a_ for _, a_ in result[b.id]] == [Attribution.AMBIGUOUS]


@pytest.mark.asyncio
async def test_rival_session_outside_the_page_still_counts(
    db_session: AsyncSession, test_user_fixture, test_workspace_fixture, test_instance_fixture,
):
    """竞争判断要看该实例下**所有**会话，不只是本页这几个。

    只看本页的话，同一条调用在第 1 页显示「可信」、翻到第 2 页变成「存疑」，
    审计结论跟着分页走就没意义了。
    """
    inst_id = test_instance_fixture.id
    shown = await _session(db_session, test_workspace_fixture, test_user_fixture, inst_id)
    hidden = await _session(db_session, test_workspace_fixture, test_user_fixture, inst_id)
    runs_shown = [await _run(db_session, shown, test_user_fixture, inst_id, 0, 30)]
    await _run(db_session, hidden, test_user_fixture, inst_id, 5, 25)
    await _call(db_session, at=10, instance_id=inst_id)

    # 只把 shown 这一个会话交给归位函数，hidden 不在入参里。
    result = await _load_attributed_calls(db_session, [shown], {shown.id: runs_shown})

    assert [a for _, a in result[shown.id]] == [Attribution.AMBIGUOUS]


@pytest.mark.asyncio
async def test_call_with_a_foreign_session_key_is_not_stolen(
    db_session: AsyncSession, test_user_fixture, test_workspace_fixture, test_instance_fixture,
):
    """带了会话键却指向别人的调用，不能因为时间凑巧就被本会话抢过来。"""
    inst_id = test_instance_fixture.id
    s = await _session(db_session, test_workspace_fixture, test_user_fixture, inst_id)
    runs = [await _run(db_session, s, test_user_fixture, inst_id, 0, 30)]
    await _call(db_session, at=10, instance_id=inst_id, session_key="someone-else")

    result = await _load_attributed_calls(db_session, [s], {s.id: runs})

    assert result[s.id] == []


@pytest.mark.asyncio
async def test_call_outside_the_run_window_is_not_attributed(
    db_session: AsyncSession, test_user_fixture, test_workspace_fixture, test_instance_fixture,
):
    inst_id = test_instance_fixture.id
    s = await _session(db_session, test_workspace_fixture, test_user_fixture, inst_id)
    runs = [await _run(db_session, s, test_user_fixture, inst_id, 0, 30)]
    await _call(db_session, at=9999, instance_id=inst_id)

    result = await _load_attributed_calls(db_session, [s], {s.id: runs})

    assert result[s.id] == []


@pytest.mark.asyncio
async def test_session_without_instance_cannot_be_inferred(
    db_session: AsyncSession, test_user_fixture, test_workspace_fixture,
):
    """不绑实例的会话（如调度会话）没有推断依据 —— 空着，不乱认。"""
    s = await _session(db_session, test_workspace_fixture, test_user_fixture, None)
    runs = [await _run(db_session, s, test_user_fixture, None, 0, 30)]
    await _call(db_session, at=10, instance_id=None)

    result = await _load_attributed_calls(db_session, [s], {s.id: runs})

    assert result[s.id] == []
