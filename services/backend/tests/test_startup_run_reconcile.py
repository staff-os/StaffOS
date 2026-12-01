"""启动时收敛上一进程遗留的在途 run。

工作台一轮对话是在 SSE 请求的生成器里驱动的，进程一没那个协程就没了，实例后来
发上来的收尾帧再也找不到落点，run 永远停在 running。2026-09-09 排查时库里积压
了 46 条这样的僵尸 run，前端的"生成回复中"会一直转下去。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.startup.run_reconcile import _ERROR_MESSAGE, reconcile_stale_runs


class _FakeResult:
    def __init__(self, values: list):
        self._values = values

    def scalars(self):
        return self

    def all(self):
        return self._values


class _FakeSession:
    def __init__(self, run_ids: list[str]):
        self._run_ids = run_ids

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, _stmt):
        return _FakeResult(self._run_ids)

    async def get(self, _model, key):
        return SimpleNamespace(id=key)


def _factory(run_ids: list[str]):
    return lambda: _FakeSession(run_ids)


def _patch_emitter(emitter):
    patcher = patch("app.services.agent_event_emitter.AgentEventEmitter")
    cls = patcher.start()
    cls.for_existing_run = AsyncMock(return_value=emitter)
    return patcher


@pytest.mark.asyncio
async def test_no_stale_runs_does_nothing():
    emitter = AsyncMock()
    patcher = _patch_emitter(emitter)
    try:
        await reconcile_stale_runs(_factory([]))
    finally:
        patcher.stop()
    emitter.run_error.assert_not_awaited()


@pytest.mark.asyncio
async def test_every_stale_run_is_failed_with_a_retryable_reason():
    """收尾走 run_error 而不是裸 UPDATE：前端要看到一条说得清原因的事件。"""
    emitter = AsyncMock()
    patcher = _patch_emitter(emitter)
    try:
        await reconcile_stale_runs(_factory(["r1", "r2", "r3"]))
    finally:
        patcher.stop()

    assert emitter.run_error.await_count == 3
    for call in emitter.run_error.await_args_list:
        assert call.args[0] == _ERROR_MESSAGE
        assert call.kwargs["retryable"] is True


@pytest.mark.asyncio
async def test_one_failure_does_not_stop_the_rest():
    """一条收不掉是常事（数据脏、事件号撞车），不能连累后面的。"""
    emitter = AsyncMock()
    emitter.run_error = AsyncMock(side_effect=[RuntimeError("boom"), None, None])
    patcher = _patch_emitter(emitter)
    try:
        await reconcile_stale_runs(_factory(["r1", "r2", "r3"]))
    finally:
        patcher.stop()

    assert emitter.run_error.await_count == 3


@pytest.mark.asyncio
async def test_query_failure_never_blocks_startup():
    """查询本身炸了也只能放过：收敛不值得挡住整个进程起不来。"""
    def _boom():
        raise RuntimeError("db down")

    await reconcile_stale_runs(_boom)
