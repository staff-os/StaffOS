"""轮内预算门禁（P2-F）。

轮间门禁把超出量的上界压到「一整轮 agent 执行」，一轮可以跑几十次模型请求，
所以那个上界形同没有。这一层用平台 LLM 网关的流水在轮中拦，把上界压到
「一次模型请求」附近。

信号来源与归因口径的说明在 ``session_budget.InTurnBudgetGuard`` 的 docstring 里，
这里测的是行为：什么时候查、查什么、什么时候拦。
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.instance import Instance
from app.models.llm_usage_log import LlmUsageLog
from app.services import session_budget
from app.services.session_budget import BudgetStatus, InTurnBudgetGuard

pytestmark = pytest.mark.asyncio


async def _log(
    db: AsyncSession,
    instance_id: str | None,
    *,
    prompt: int = 0,
    completion: int = 0,
    total: int = 0,
    at: datetime | None = None,
) -> None:
    db.add(LlmUsageLog(
        id=str(uuid.uuid4()),
        instance_id=instance_id,
        provider="anthropic",
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=total,
        **({"created_at": at} if at is not None else {}),
    ))
    await db.commit()


# ── instance_tokens_since ───────────────────────────────────────────────


async def test_sums_prompt_plus_completion(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """口径与 AgentRun 的 input+output 对齐。"""
    since = await session_budget.db_now(db_session)
    await _log(db_session, test_instance_fixture.id, prompt=100, completion=30)
    await _log(db_session, test_instance_fixture.id, prompt=7, completion=3)

    used = await session_budget.instance_tokens_since(
        db_session, test_instance_fixture.id, since,
    )
    assert used == 140


async def test_ignores_total_tokens_column(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """历史数据里 anthropic-messages 的 total_tokens 记的是 0，不能靠它。"""
    since = await session_budget.db_now(db_session)
    await _log(db_session, test_instance_fixture.id, prompt=500, completion=100, total=0)

    used = await session_budget.instance_tokens_since(
        db_session, test_instance_fixture.id, since,
    )
    assert used == 600


async def test_only_counts_rows_after_the_window_start(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """本轮之前的开销已经算在 used_before 里了，再算一遍就是重复计数。"""
    old = datetime.now(timezone.utc) - timedelta(hours=1)
    await _log(db_session, test_instance_fixture.id, prompt=9999, at=old)
    since = await session_budget.db_now(db_session)
    await _log(db_session, test_instance_fixture.id, prompt=10)

    used = await session_budget.instance_tokens_since(
        db_session, test_instance_fixture.id, since,
    )
    assert used == 10


async def test_other_instances_do_not_count(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    since = await session_budget.db_now(db_session)
    await _log(db_session, None, prompt=800)  # 平台自身的推理，没有实例
    await _log(db_session, test_instance_fixture.id, prompt=5)

    used = await session_budget.instance_tokens_since(
        db_session, test_instance_fixture.id, since,
    )
    assert used == 5


# ── InTurnBudgetGuard ───────────────────────────────────────────────────


async def test_disarmed_without_a_budget(db_session: AsyncSession):
    """没挂预算的会话占绝大多数，一次查询都不该发。"""
    guard = await session_budget.in_turn_guard(
        db_session, instance_id="i-1", status=BudgetStatus(limit=None, used=0),
    )
    assert guard.armed is False
    assert await guard.tripped(_exploding_db()) is False


async def test_disarmed_without_an_instance(db_session: AsyncSession):
    """任务会话不绑实例，网关流水无从归因。"""
    guard = await session_budget.in_turn_guard(
        db_session, instance_id="", status=BudgetStatus(limit=100, used=0),
    )
    assert guard.armed is False


async def test_trips_when_the_turn_burns_past_the_limit(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    since = await session_budget.db_now(db_session)
    guard = InTurnBudgetGuard(
        instance_id=test_instance_fixture.id,
        status=BudgetStatus(limit=1000, used=900),
        since=since,
        poll_interval_s=0,
    )

    await _log(db_session, test_instance_fixture.id, prompt=50, completion=20)
    assert await guard.tripped(db_session) is False  # 900 + 70

    await _log(db_session, test_instance_fixture.id, prompt=40)
    assert await guard.tripped(db_session) is True  # 900 + 110


async def test_stays_tripped_and_stops_querying(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """拦下之后调用方还会继续读收尾帧，不能每帧再查一次库。"""
    since = await session_budget.db_now(db_session)
    guard = InTurnBudgetGuard(
        instance_id=test_instance_fixture.id,
        status=BudgetStatus(limit=10, used=10),
        since=since,
        poll_interval_s=0,
    )
    assert await guard.tripped(db_session) is True
    assert await guard.tripped(_exploding_db()) is True


async def test_polling_is_throttled(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """一轮里帧可能上千，每帧查一次库是纯浪费。"""
    since = await session_budget.db_now(db_session)
    guard = InTurnBudgetGuard(
        instance_id=test_instance_fixture.id,
        status=BudgetStatus(limit=1, used=0),
        since=since,
        poll_interval_s=3600,
    )
    await _log(db_session, test_instance_fixture.id, prompt=999)

    # 节流窗口内：一次都不该查，自然也拦不下来。
    assert await guard.tripped(_exploding_db()) is False


class _ExplodingDb:
    """被调到就说明多查了一次库。"""

    async def scalar(self, *_a, **_kw):  # noqa: ANN002, ANN003
        raise AssertionError("门禁不该在这里查数据库")


def _exploding_db() -> AsyncSession:
    return _ExplodingDb()  # type: ignore[return-value]
