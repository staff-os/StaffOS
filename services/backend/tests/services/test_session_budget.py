"""会话 / 定时任务 token 预算的用量聚合与门禁。"""

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BudgetExhaustedError
from app.models.agent_run import AgentRun
from app.models.instance import Instance
from app.models.instance_schedule import InstanceSchedule
from app.models.user import User
from app.models.workbench_session import WorkbenchSession
from app.models.workspace import Workspace
from app.services import session_budget

pytestmark = pytest.mark.asyncio


async def _add_run(
    db: AsyncSession,
    session: WorkbenchSession,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cached_tokens: int = 0,
    deleted: bool = False,
    status: str = "completed",
) -> AgentRun:
    run = AgentRun(
        session_id=session.id,
        user_id=session.user_id,
        instance_id=session.instance_id,
        goal="t",
        status=status,
        usage_input_tokens=input_tokens,
        usage_output_tokens=output_tokens,
        usage_cached_tokens=cached_tokens,
        deleted_at=datetime.now(timezone.utc) if deleted else None,
    )
    db.add(run)
    await db.commit()
    return run


async def test_used_sums_input_and_output(
    db_session: AsyncSession, workbench_session_fixture: WorkbenchSession,
):
    await _add_run(db_session, workbench_session_fixture, input_tokens=100, output_tokens=30)
    await _add_run(db_session, workbench_session_fixture, input_tokens=7, output_tokens=3)

    used = await session_budget.session_tokens_used(db_session, workbench_session_fixture.id)
    assert used == 140


async def test_failed_runs_count_toward_the_budget(
    db_session: AsyncSession, workbench_session_fixture: WorkbenchSession,
):
    """聚合不按 status 过滤，失败的轮次照样占额度。

    反复失败恰恰是最该被拦下的那种跑法：每一轮都读了上下文、也吐了一部分内容，
    只是最后没收成。放它过去等于给了一条绕过上限的路。
    """
    await _add_run(
        db_session, workbench_session_fixture,
        input_tokens=100, output_tokens=30, status="completed",
    )
    await _add_run(
        db_session, workbench_session_fixture,
        input_tokens=900, output_tokens=12, status="failed",
    )

    used = await session_budget.session_tokens_used(db_session, workbench_session_fixture.id)
    assert used == 1042


async def test_cached_tokens_do_not_count(
    db_session: AsyncSession, workbench_session_fixture: WorkbenchSession,
):
    """cached 是 input 里被折价复用的那一部分，引擎已经在 input_tokens 里报过一次。"""
    await _add_run(
        db_session, workbench_session_fixture,
        input_tokens=100, output_tokens=0, cached_tokens=90,
    )
    used = await session_budget.session_tokens_used(db_session, workbench_session_fixture.id)
    assert used == 100


async def test_soft_deleted_runs_do_not_count(
    db_session: AsyncSession, workbench_session_fixture: WorkbenchSession,
):
    await _add_run(db_session, workbench_session_fixture, input_tokens=50, output_tokens=0)
    await _add_run(
        db_session, workbench_session_fixture,
        input_tokens=1000, output_tokens=1000, deleted=True,
    )
    used = await session_budget.session_tokens_used(db_session, workbench_session_fixture.id)
    assert used == 50


async def test_no_budget_is_never_exhausted(
    db_session: AsyncSession, workbench_session_fixture: WorkbenchSession,
):
    """没挂预算的会话：不查用量，exhausted 恒 False —— 绝大多数会话走这条路。"""
    await _add_run(db_session, workbench_session_fixture, input_tokens=10**9, output_tokens=0)

    status = await session_budget.session_budget_status(db_session, workbench_session_fixture)
    assert status.limit is None
    assert status.used == 0
    assert status.exhausted is False
    assert status.remaining is None
    # 门禁放行
    await session_budget.ensure_session_budget(db_session, workbench_session_fixture)


async def test_exhausted_at_exactly_the_limit(
    db_session: AsyncSession, workbench_session_fixture: WorkbenchSession,
):
    """边界取 >=：正好用满就该拦，不能等到超出去。"""
    workbench_session_fixture.budget_tokens = 100
    await db_session.commit()
    await _add_run(db_session, workbench_session_fixture, input_tokens=60, output_tokens=40)

    status = await session_budget.session_budget_status(db_session, workbench_session_fixture)
    assert status.used == 100
    assert status.exhausted is True
    assert status.remaining == 0

    with pytest.raises(BudgetExhaustedError) as exc:
        await session_budget.ensure_session_budget(db_session, workbench_session_fixture)
    assert exc.value.status_code == 409
    assert exc.value.limit == 100
    assert exc.value.used == 100


async def test_under_the_limit_passes(
    db_session: AsyncSession, workbench_session_fixture: WorkbenchSession,
):
    workbench_session_fixture.budget_tokens = 100
    await db_session.commit()
    await _add_run(db_session, workbench_session_fixture, input_tokens=60, output_tokens=39)

    status = await session_budget.ensure_session_budget(
        db_session, workbench_session_fixture,
    )
    assert status.remaining == 1


async def test_raising_the_budget_resumes(
    db_session: AsyncSession, workbench_session_fixture: WorkbenchSession,
):
    """「改预算自动恢复」：exhausted 是派生量，没有暂停状态要清。"""
    workbench_session_fixture.budget_tokens = 100
    await db_session.commit()
    await _add_run(db_session, workbench_session_fixture, input_tokens=100, output_tokens=0)

    with pytest.raises(BudgetExhaustedError):
        await session_budget.ensure_session_budget(db_session, workbench_session_fixture)

    workbench_session_fixture.budget_tokens = 200
    await db_session.commit()
    await session_budget.ensure_session_budget(db_session, workbench_session_fixture)


async def test_missing_session_is_treated_as_no_budget(db_session: AsyncSession):
    """查不到会话时不能编一个「超预算」把正在跑的编排掐掉。"""
    status = await session_budget.session_budget_status_by_id(db_session, str(uuid.uuid4()))
    assert status.limit is None
    assert status.exhausted is False


async def test_schedule_budget_accumulates_across_sessions(
    db_session: AsyncSession,
    test_user_fixture: User,
    test_workspace_fixture: Workspace,
    test_instance_fixture: Instance,
):
    """定时任务每次触发新建会话，累计量必须跨会话求和 —— 否则门禁永远在 used=0 时执行。"""
    schedule = InstanceSchedule(
        instance_id=test_instance_fixture.id,
        created_by=test_user_fixture.id,
        name="nightly",
        schedule_type="cron",
        cron_expr="0 3 * * *",
        message_template="跑一下",
        budget_tokens=250,
    )
    db_session.add(schedule)
    await db_session.commit()

    for tokens in (100, 100):
        s = WorkbenchSession(
            workspace_id=test_workspace_fixture.id,
            user_id=test_user_fixture.id,
            instance_id=test_instance_fixture.id,
            title="定时任务",
            status="active",
            schedule_id=schedule.id,
        )
        db_session.add(s)
        await db_session.commit()
        await _add_run(db_session, s, input_tokens=tokens, output_tokens=0)

    # 同一实例下不属于该定时任务的会话不该被算进来
    other = WorkbenchSession(
        workspace_id=test_workspace_fixture.id,
        user_id=test_user_fixture.id,
        instance_id=test_instance_fixture.id,
        title="手动单聊",
        status="active",
    )
    db_session.add(other)
    await db_session.commit()
    await _add_run(db_session, other, input_tokens=10**6, output_tokens=0)

    status = await session_budget.schedule_budget_status(db_session, schedule)
    assert status.used == 200
    assert status.exhausted is False

    batch = await session_budget.schedule_tokens_used_map(db_session, [schedule.id])
    assert batch == {schedule.id: 200}

    # 再跑一次就撞上限
    third = WorkbenchSession(
        workspace_id=test_workspace_fixture.id,
        user_id=test_user_fixture.id,
        instance_id=test_instance_fixture.id,
        title="定时任务",
        status="active",
        schedule_id=schedule.id,
    )
    db_session.add(third)
    await db_session.commit()
    await _add_run(db_session, third, input_tokens=50, output_tokens=0)

    with pytest.raises(BudgetExhaustedError) as exc:
        await session_budget.ensure_schedule_budget(db_session, schedule)
    assert exc.value.message_key == "errors.workbench.budget_exhausted.schedule"
