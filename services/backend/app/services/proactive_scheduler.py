"""Proactive memory scheduler — platform-level proactive conversation trigger.

Runs as a periodic background task (60s interval) during lifespan. For each
running instance, checks three trigger conditions:

1. **Idle trigger**: No conversation in the last N hours (default 4h).
   Generates a follow-up message based on recent memories.

2. **Business trigger**: A workspace_task assigned to this agent is due
   within 1 hour. Reminds the agent about the approaching deadline.

3. **Memory-driven** (QwenPaw only): The agent's ``interests.yaml`` has
   active interest topics that haven't been discussed in 7+ days.

When a trigger fires, creates a one-time InstanceSchedule with ``[PROACTIVE]``
prefix in the message template and immediately dispatches it via
``instance_schedule_service.execute_schedule_run()``.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.models.base import not_deleted
from app.models.instance import Instance, InstanceStatus

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 60
IDLE_THRESHOLD_HOURS = 4
TASK_DUE_REMINDER_HOURS = 1
INTEREST_STALE_DAYS = 7
PROACTIVE_PREFIX = "[PROACTIVE]"


class ProactiveScheduler:
    """Periodically checks all running instances for proactive triggers."""

    def __init__(self, session_factory, check_interval: int = POLL_INTERVAL_S):
        self._session_factory = session_factory
        self._interval = check_interval
        self._task: asyncio.Task | None = None
        self._last_check: datetime | None = None

    def start(self):
        self._task = asyncio.create_task(self._loop())
        logger.info("ProactiveScheduler started (interval=%ds)", self._interval)

    async def stop(self):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("ProactiveScheduler stopped")

    async def _loop(self):
        # Give the system time to fully start up before first check
        await asyncio.sleep(30)
        while True:
            try:
                await asyncio.sleep(self._interval)
                await self._check()
            except asyncio.CancelledError:
                break
            except Exception as e:  # noqa: BLE001
                logger.exception("ProactiveScheduler error: %s", e)
                await asyncio.sleep(30)

    async def _check(self):
        """Scan all running instances with proactive enabled and fire triggers."""
        from app.models.instance_schedule import InstanceSchedule
        from app.services import instance_schedule_service

        async with self._session_factory() as db:
            result = await db.execute(
                select(Instance).where(
                    Instance.status == InstanceStatus.running,
                    Instance.proactive_enabled.is_(True),
                    not_deleted(Instance),
                )
            )
            instances = result.scalars().all()

            for instance in instances:
                try:
                    trigger = await self._evaluate_triggers(db, instance)
                    if trigger is None:
                        continue

                    # Create a one-time schedule and fire it immediately
                    schedule = InstanceSchedule(
                        instance_id=instance.id,
                        created_by=instance.created_by,
                        name=f"proactive-{trigger['type']}",
                        schedule_type="once",
                        run_at=datetime.now(timezone.utc),
                        message_template=f"{PROACTIVE_PREFIX} {trigger['message']}",
                        is_active=True,
                        timeout_minutes=15,
                        is_proactive=True,
                    )
                    db.add(schedule)
                    await db.commit()
                    await db.refresh(schedule)

                    asyncio.create_task(
                        instance_schedule_service.execute_schedule_run(schedule.id)
                    )
                    logger.info(
                        "ProactiveScheduler: triggered %s for instance %s (%s)",
                        trigger["type"], instance.id, instance.name,
                    )
                except Exception as e:  # noqa: BLE001
                    logger.warning(
                        "ProactiveScheduler: error for instance %s: %s",
                        instance.id, e,
                    )

            # No-op when no instances have proactive enabled — avoid log spam
            if not instances:
                logger.debug("ProactiveScheduler: no instances with proactive_enabled")

    async def _evaluate_triggers(
        self, db, instance: Instance,
    ) -> dict | None:
        """Check all trigger conditions for an instance. Returns the first match."""
        # 1. Idle trigger — check last conversation time
        idle_trigger = await self._check_idle(db, instance)
        if idle_trigger:
            return idle_trigger

        # 2. Business trigger — check upcoming task deadlines
        business_trigger = await self._check_task_deadlines(db, instance)
        if business_trigger:
            return business_trigger

        # 3. Memory-driven — 只有自带记忆系统的引擎才产得出 digest/interests
        from app.services.runtime.registries.runtime_registry import spec_of
        if spec_of(instance.runtime).has_native_memory:
            memory_trigger = await self._check_stale_interests(db, instance)
            if memory_trigger:
                return memory_trigger

        return None

    async def _check_idle(self, db, instance: Instance) -> dict | None:
        """Check if the instance has been idle beyond the threshold."""
        from app.models.workspace_message import WorkspaceMessage

        # Find the most recent message involving this instance
        result = await db.execute(
            select(WorkspaceMessage.created_at)
            .where(
                WorkspaceMessage.sender_id == instance.id,
                WorkspaceMessage.deleted_at.is_(None),
            )
            .order_by(WorkspaceMessage.created_at.desc())
            .limit(1)
        )
        row = result.first()
        if row is None:
            # No messages at all — don't trigger on brand new instances
            return None

        last_msg_at = row[0]
        if last_msg_at.tzinfo is None:
            last_msg_at = last_msg_at.replace(tzinfo=timezone.utc)

        idle_duration = datetime.now(timezone.utc) - last_msg_at
        if idle_duration < timedelta(hours=IDLE_THRESHOLD_HOURS):
            return None

        # Build a follow-up message based on recent memories
        from app.services.memory_service import build_memory_context
        memory_ctx = await build_memory_context(instance, db)

        if memory_ctx:
            message = (
                f"距离上次对话已过去 {int(idle_duration.total_seconds() / 3600)} 小时。"
                f"根据你的记忆，以下是近期的重要内容：\n{memory_ctx}\n\n"
                "请基于以上记忆，主动向用户发起一个有价值的跟进对话。"
            )
        else:
            message = (
                f"距离上次对话已过去 {int(idle_duration.total_seconds() / 3600)} 小时。"
                "请主动向用户发起一个有价值的跟进对话，了解近期工作进展。"
            )

        return {"type": "idle", "message": message}

    async def _check_task_deadlines(self, db, instance: Instance) -> dict | None:
        """Check for upcoming task deadlines assigned to this instance."""
        from app.models.workspace_task import WorkspaceTask

        now = datetime.now(timezone.utc)
        deadline_window = now + timedelta(hours=TASK_DUE_REMINDER_HOURS)  # noqa: F841 — 截止提醒占位，见下方 TODO

        result = await db.execute(
            select(WorkspaceTask)
            .where(
                WorkspaceTask.assignee_instance_id == instance.id,
                WorkspaceTask.status.in_(["pending", "in_progress"]),
                WorkspaceTask.deleted_at.is_(None),
            )
            .limit(5)
        )
        tasks = result.scalars().all()  # noqa: F841 — 同上

        # Check for tasks with deadlines approaching
        # WorkspaceTask doesn't have a deadline field directly, but we can check
        # completed_at or other date fields. For now, we skip this if no deadline
        # field exists — this trigger is a placeholder for future task deadline support.
        # TODO: When WorkspaceTask gains a deadline field, implement deadline-based trigger
        return None

    async def _check_stale_interests(self, db, instance: Instance) -> dict | None:
        """Check if QwenPaw agent has stale interest topics (QwenPaw only)."""
        from app.services.memory_service import read_digest

        digest = await read_digest(instance, db)
        if not digest or not digest.interests:
            return None

        # Check if any interest hasn't been discussed recently
        # For now, if the last dream was more than INTEREST_STALE_DAYS ago,
        # trigger a conversation about interests
        if digest.last_dream_at is None:
            return None

        if digest.last_dream_at.tzinfo is None:
            digest.last_dream_at = digest.last_dream_at.replace(tzinfo=timezone.utc)

        days_since_dream = (
            datetime.now(timezone.utc) - digest.last_dream_at
        ).days
        if days_since_dream < INTEREST_STALE_DAYS:
            return None

        interests_str = ", ".join(digest.interests[:3])
        message = (
            f"你对以下主题有兴趣：{interests_str}。"
            f"距离上次整理已过去 {days_since_dream} 天，"
            "请主动向用户分享你对这些主题的最新想法或发现。"
        )

        return {"type": "memory", "message": message}
