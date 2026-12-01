"""定时任务的触发历史、失败分级与触发抖动。"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.instance import Instance
from app.models.instance_schedule import InstanceSchedule
from app.models.instance_schedule_run import InstanceScheduleRun
from app.models.user import User
from app.services import instance_schedule_runner as runner, instance_schedule_service as svc

# 不写 pytestmark：本文件里分级与抖动那两组是同步用例，而 asyncio_mode="auto"
# 已经会自动认出异步用例。加了模块级 mark 反而让同步用例被打上 asyncio 标记而告警。


@pytest.fixture(autouse=True)
def _service_uses_test_db(monkeypatch):
    """服务模块在 import 期就抓走了 ``async_session_factory``，conftest 替换的是
    ``app.core.deps`` 上那个引用，抓不到这里。逐个测试补一次指向。"""
    from app.core import deps

    monkeypatch.setattr(svc, "async_session_factory", deps.async_session_factory)


@pytest.fixture(autouse=True)
def _clean_run_context():
    """ContextVar 是按 task 隔离的，但 pytest-asyncio 可能复用同一个 task。"""
    svc._CURRENT_RUN_ID.set(None)
    yield
    svc._CURRENT_RUN_ID.set(None)


async def _make_schedule(
    db: AsyncSession, instance: Instance, user: User, **kw,
) -> InstanceSchedule:
    schedule = InstanceSchedule(
        instance_id=instance.id, created_by=user.id, name="每日巡检",
        schedule_type="cron", cron_expr="0 9 * * *",
        message_template="巡检一下", **kw,
    )
    db.add(schedule)
    await db.commit()
    return schedule


async def _runs(db: AsyncSession, schedule_id: str) -> list[InstanceScheduleRun]:
    return list((await db.execute(
        select(InstanceScheduleRun)
        .where(InstanceScheduleRun.schedule_id == schedule_id)
        .order_by(InstanceScheduleRun.created_at.asc())
    )).scalars().all())


# ── 失败分级 ────────────────────────────────────────────────

def test_classify_resource_gone_pauses():
    assert svc._classify_failure("gone", "实例已不存在") == (
        "resource_gone", svc._ACTION_PAUSE,
    )


@pytest.mark.parametrize("error", [
    "HTTP 429 Too Many Requests",
    "upstream rate limit exceeded",
    "quota exhausted for this key",
    "请求过于频繁，请稍后再试",
])
def test_classify_rate_limit_only_records(error):
    assert svc._classify_failure("failed", error) == ("rate_limit", svc._ACTION_RECORD)


@pytest.mark.parametrize("status", ["offline", "timeout"])
def test_classify_transient_still_counts(status):
    error_type, action = svc._classify_failure(status, "连不上")
    assert (error_type, action) == (status, svc._ACTION_COUNT)


def test_classify_unknown_counts():
    assert svc._classify_failure("failed", "stream blew up") == (
        "internal", svc._ACTION_COUNT,
    )


def test_rate_limit_wins_over_generic_failure():
    """限流是在 status='failed' 底下的，靠错误正文认出来 —— 顺序不能反。"""
    assert svc._classify_failure("failed", "429")[1] == svc._ACTION_RECORD


# ── 分级的实际处置 ──────────────────────────────────────────

async def test_rate_limit_does_not_inflate_failure_count(
    db_session: AsyncSession, test_instance_fixture: Instance, test_user_fixture: User,
):
    """那个计数在界面上说的是「这个任务在坏掉」，被上游限流不算坏掉。"""
    schedule = await _make_schedule(db_session, test_instance_fixture, test_user_fixture)

    await svc._mark_failure(schedule.id, "failed", "429 Too Many Requests")

    await db_session.refresh(schedule)
    assert schedule.consecutive_failures == 0
    assert schedule.is_active is True
    assert schedule.last_status == "failed"


async def test_ordinary_failure_counts(
    db_session: AsyncSession, test_instance_fixture: Instance, test_user_fixture: User,
):
    schedule = await _make_schedule(db_session, test_instance_fixture, test_user_fixture)

    await svc._mark_failure(schedule.id, "failed", "stream blew up")
    await svc._mark_failure(schedule.id, "timeout", "执行超过 30 分钟未完成")

    await db_session.refresh(schedule)
    assert schedule.consecutive_failures == 2
    assert schedule.is_active is True


async def test_resource_gone_auto_pauses_with_reason(
    db_session: AsyncSession, test_instance_fixture: Instance, test_user_fixture: User,
):
    """引用的实例没了就不可能再成功，继续每分钟重试只是白烧轮询。"""
    schedule = await _make_schedule(db_session, test_instance_fixture, test_user_fixture)

    await svc._mark_failure(schedule.id, "gone", "实例或创建者已不存在，任务已自动暂停")

    await db_session.refresh(schedule)
    assert schedule.is_active is False
    assert schedule.paused_reason == "实例或创建者已不存在，任务已自动暂停"
    # 落库的状态归一成 failed，不给界面多造一种状态灯
    assert schedule.last_status == "failed"


async def test_success_clears_paused_reason(
    db_session: AsyncSession, test_instance_fixture: Instance, test_user_fixture: User,
):
    """留着会在一个正在正常跑的任务旁边挂一条自相矛盾的说明。"""
    schedule = await _make_schedule(
        db_session, test_instance_fixture, test_user_fixture,
        is_active=False, paused_reason="实例已不存在",
    )

    await svc._mark_success(schedule.id, "session-1")

    await db_session.refresh(schedule)
    assert schedule.paused_reason is None
    assert schedule.consecutive_failures == 0


# ── run 历史 ────────────────────────────────────────────────

async def test_run_record_opens_and_closes(
    db_session: AsyncSession, test_instance_fixture: Instance, test_user_fixture: User,
):
    schedule = await _make_schedule(db_session, test_instance_fixture, test_user_fixture)

    await svc._open_run_record(schedule.id, trigger="manual")
    await svc._mark_success(schedule.id, "session-abc")

    rows = await _runs(db_session, schedule.id)
    assert len(rows) == 1
    assert rows[0].trigger == "manual"
    assert rows[0].status == "success"
    assert rows[0].session_id == "session-abc"
    assert rows[0].finished_at is not None
    assert rows[0].error_type is None


async def test_run_record_carries_error_type(
    db_session: AsyncSession, test_instance_fixture: Instance, test_user_fixture: User,
):
    schedule = await _make_schedule(db_session, test_instance_fixture, test_user_fixture)

    await svc._open_run_record(schedule.id, trigger="schedule")
    await svc._mark_failure(schedule.id, "failed", "429 rate limit")

    rows = await _runs(db_session, schedule.id)
    assert len(rows) == 1
    assert rows[0].status == "failed"
    assert rows[0].error_type == "rate_limit"
    assert rows[0].trigger == "schedule"


async def test_close_is_idempotent(
    db_session: AsyncSession, test_instance_fixture: Instance, test_user_fixture: User,
):
    """``execute_schedule_run`` 的 finally 有一条兜底 close，没有幂等就会把刚记成
    success 的行盖成 failed。"""
    schedule = await _make_schedule(db_session, test_instance_fixture, test_user_fixture)

    await svc._open_run_record(schedule.id, trigger="schedule")
    await svc._mark_success(schedule.id, "session-1")
    await svc._close_run_record("failed", error_type="internal", error="未收尾")

    rows = await _runs(db_session, schedule.id)
    assert len(rows) == 1
    assert rows[0].status == "success"
    assert rows[0].error_type is None


async def test_close_without_open_is_a_noop(
    db_session: AsyncSession, test_instance_fixture: Instance, test_user_fixture: User,
):
    schedule = await _make_schedule(db_session, test_instance_fixture, test_user_fixture)

    await svc._close_run_record("failed", error_type="internal", error="x")

    assert await _runs(db_session, schedule.id) == []


async def test_history_accumulates_across_triggers(
    db_session: AsyncSession, test_instance_fixture: Instance, test_user_fixture: User,
):
    """``last_*`` 只留得住最后一次，这张表要答得出「什么时候开始不对的」。"""
    schedule = await _make_schedule(db_session, test_instance_fixture, test_user_fixture)

    for _ in range(3):
        await svc._open_run_record(schedule.id, trigger="schedule")
        await svc._mark_failure(schedule.id, "offline", "AI 员工实例未连接")
    await svc._open_run_record(schedule.id, trigger="manual")
    await svc._mark_success(schedule.id, "session-ok")

    rows = await _runs(db_session, schedule.id)
    # run 行沿用与 last_status 同一套状态词；只有 'gone' 会被归一成 'failed'。
    assert [r.status for r in rows] == ["offline", "offline", "offline", "success"]
    assert [r.error_type for r in rows] == ["offline", "offline", "offline", None]

    await db_session.refresh(schedule)
    # 成功把计数清零了 —— 单看 schedule 已经看不出之前失败过
    assert schedule.consecutive_failures == 0


# ── 抖动 ────────────────────────────────────────────────────

def test_jitter_stays_within_bounds():
    for interval in (60, 300, 3600, 86400):
        for _ in range(200):
            d = runner._jitter_delay(interval)
            assert runner._JITTER_MIN_S <= d <= runner._JITTER_MAX_S


def test_jitter_never_outruns_the_poll_interval():
    """抖过头就会抖到下一个触发点之后去，那是把任务推丢而不是错开。"""
    for _ in range(200):
        assert runner._jitter_delay(60) <= 60


def test_jitter_lower_bound_holds_for_tiny_intervals():
    """间隔小到 15% 不足 5 秒时仍取下限，不能退化成 0。"""
    for _ in range(50):
        assert runner._jitter_delay(1) >= runner._JITTER_MIN_S


def test_jitter_caps_at_nine_minutes():
    """上限存在的意义是别越过最小的常用周期。"""
    for _ in range(200):
        assert runner._jitter_delay(86400) <= 9 * 60
