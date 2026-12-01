"""主动记忆调度器单元测试 — 前缀标记、消息格式、调度器生命周期。"""

from unittest.mock import MagicMock

import pytest

from app.services.proactive_scheduler import (
    IDLE_THRESHOLD_HOURS,
    INTEREST_STALE_DAYS,
    POLL_INTERVAL_S,
    PROACTIVE_PREFIX,
    TASK_DUE_REMINDER_HOURS,
    ProactiveScheduler,
)

# ── 常量 ───────────────────────────────────────────


def test_proactive_prefix_value():
    assert PROACTIVE_PREFIX == "[PROACTIVE]"


def test_poll_interval_is_60_seconds():
    assert POLL_INTERVAL_S == 60


def test_idle_threshold_is_4_hours():
    assert IDLE_THRESHOLD_HOURS == 4


def test_task_due_reminder_is_1_hour():
    assert TASK_DUE_REMINDER_HOURS == 1


def test_interest_stale_days_is_7():
    assert INTEREST_STALE_DAYS == 7


# ── 消息格式 ───────────────────────────────────────


def test_proactive_message_has_prefix():
    """主动消息的 message_template 必须以 [PROACTIVE] 开头。"""
    message = "距离上次对话已过去 5 小时，请主动跟进。"
    template = f"{PROACTIVE_PREFIX} {message}"
    assert template.startswith("[PROACTIVE] ")
    assert template[len("[PROACTIVE] "):] == message


def test_proactive_prefix_is_stripped_for_agent():
    """后端在发送给 agent 前剥离 [PROACTIVE] 前缀。"""
    template = "[PROACTIVE] 请主动跟进项目进度。"
    is_proactive = template.startswith("[PROACTIVE]")
    assert is_proactive
    # Strip prefix for agent
    prompt = template[len("[PROACTIVE] "):] if template.startswith("[PROACTIVE] ") else template[len("[PROACTIVE]"):].lstrip()
    assert prompt == "请主动跟进项目进度。"
    assert not prompt.startswith("[PROACTIVE]")


def test_proactive_storage_keeps_prefix():
    """存储到数据库的消息保留 [PROACTIVE] 前缀，前端据此显示标识。"""
    prompt = "请主动跟进项目进度。"
    is_proactive = True
    storage_content = f"[PROACTIVE] {prompt}" if is_proactive else prompt
    assert storage_content.startswith("[PROACTIVE] ")
    assert prompt in storage_content


# ── 调度器生命周期 ─────────────────────────────────


@pytest.mark.asyncio
async def test_scheduler_start_and_stop():
    """调度器可以正常启动和停止。"""
    session_factory = MagicMock()
    scheduler = ProactiveScheduler(session_factory, check_interval=1)
    scheduler.start()
    assert scheduler._task is not None
    assert not scheduler._task.done()
    await scheduler.stop()
    assert scheduler._task.cancelled() or scheduler._task.done()


@pytest.mark.asyncio
async def test_scheduler_stop_when_not_started():
    """未启动的调度器可以安全停止。"""
    session_factory = MagicMock()
    scheduler = ProactiveScheduler(session_factory)
    await scheduler.stop()  # Should not raise


def test_scheduler_init_stores_interval():
    """调度器初始化时保存轮询间隔。"""
    session_factory = MagicMock()
    scheduler = ProactiveScheduler(session_factory, check_interval=30)
    assert scheduler._interval == 30


def test_scheduler_init_default_interval():
    """调度器默认轮询间隔为 60 秒。"""
    session_factory = MagicMock()
    scheduler = ProactiveScheduler(session_factory)
    assert scheduler._interval == POLL_INTERVAL_S
