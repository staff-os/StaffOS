"""Background poller for instance scheduled tasks (cron periodic + once).

Every 60s scans active InstanceSchedule rows and fires those whose trigger time
has passed. cron expressions are evaluated in the server's local wall-clock time
(container TZ, e.g. Asia/Shanghai) so "每天 9 点" means local 9am; once tasks use
their absolute UTC run_at. Each fire is dispatched via asyncio.create_task because
a run may take many minutes and must not block the poll loop.
"""

import asyncio
import logging
import random
from datetime import datetime, timezone

from croniter import croniter
from sqlalchemy import select

from app.models.instance_schedule import InstanceSchedule
from app.services import instance_schedule_service

logger = logging.getLogger(__name__)

# 触发抖动：轮询间隔的 15%，下限 5 秒、上限 9 分钟。
#
# 「每天 9 点」是人写 cron 时的默认选择，于是同一秒会有一大批任务同时到点，而每
# 次触发都要建会话、等隧道连上、拉起一轮模型调用 —— 尖峰是真实的。上限压在 9 分
# 钟以内是为了不越过最小的常用周期（每 10 分钟一次），否则抖着抖着就抖过了下一
# 个触发点。
_JITTER_RATIO = 0.15
_JITTER_MIN_S = 5.0
_JITTER_MAX_S = 9 * 60.0


def _jitter_delay(interval_s: float) -> float:
    """本次触发要推迟多久。区间 ``[_JITTER_MIN_S, _JITTER_MAX_S]``，均匀取值。"""
    upper = max(_JITTER_MIN_S, min(interval_s * _JITTER_RATIO, _JITTER_MAX_S))
    return random.uniform(_JITTER_MIN_S, upper)


def _as_utc(dt: datetime) -> datetime:
    """Normalize a possibly-naive datetime to aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def _fire_after_jitter(schedule_id: str, delay_s: float) -> None:
    """睡够抖动时长再真正触发。``is_running`` 复查放在睡醒之后。"""
    await asyncio.sleep(delay_s)
    if instance_schedule_service.is_running(schedule_id):
        logger.info("instance schedule %s already running after jitter, skip", schedule_id)
        return
    await instance_schedule_service.execute_schedule_run(schedule_id)


class InstanceScheduleRunner:
    """Checks instance_schedules every 60s, fires matching cron/once triggers."""

    def __init__(self, session_factory, check_interval: int = 60):
        self._session_factory = session_factory
        self._interval = check_interval
        self._task: asyncio.Task | None = None
        self._last_check: datetime | None = None

    def start(self):
        self._task = asyncio.create_task(self._loop())
        logger.info("InstanceScheduleRunner started (interval=%ds)", self._interval)

    async def stop(self):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("InstanceScheduleRunner stopped")

    async def _loop(self):
        while True:
            try:
                await asyncio.sleep(self._interval)
                await self._check()
            except asyncio.CancelledError:
                break
            except Exception as e:  # noqa: BLE001
                logger.exception("InstanceScheduleRunner error: %s", e)
                await asyncio.sleep(30)

    async def _check(self):
        now_local = datetime.now()  # naive local wall clock — for cron
        now_utc = datetime.now(timezone.utc)  # aware — for once
        prev_local = self._last_check or now_local
        self._last_check = now_local

        async with self._session_factory() as db:
            result = await db.execute(
                select(InstanceSchedule).where(
                    InstanceSchedule.is_active,
                    InstanceSchedule.deleted_at.is_(None),
                )
            )
            schedules = result.scalars().all()

            for schedule in schedules:
                if instance_schedule_service.is_running(schedule.id):
                    continue
                try:
                    if schedule.schedule_type == "once":
                        if schedule.run_at is None:
                            continue
                        if _as_utc(schedule.run_at) <= now_utc:
                            # 先失效再触发，避免下一轮重复执行（停机错过的 once 会补触发）。
                            schedule.is_active = False
                            await db.commit()
                            # once 不抖：用户指定了一个具体时刻，推迟几分钟是违背预期的。
                            # 抖动要解决的是「一批 cron 撞在同一秒」，once 不成批。
                            asyncio.create_task(
                                instance_schedule_service.execute_schedule_run(schedule.id)
                            )
                    else:
                        if not schedule.cron_expr:
                            continue
                        next_fire = croniter(schedule.cron_expr, prev_local).get_next(datetime)
                        if next_fire <= now_local:
                            asyncio.create_task(_fire_after_jitter(
                                schedule.id, _jitter_delay(self._interval),
                            ))
                except Exception as e:  # noqa: BLE001
                    logger.warning(
                        "instance schedule %s cron error: %s", schedule.id, e
                    )
