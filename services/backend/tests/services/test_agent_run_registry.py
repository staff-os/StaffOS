
import pytest

from app.services.agent_run_registry import AgentRunRegistry


@pytest.mark.asyncio
async def test_register_and_signal_cancel():
    reg = AgentRunRegistry()
    cancel = reg.register("run_1")
    assert not cancel.is_set()
    reg.signal_cancel("run_1")
    assert cancel.is_set()


@pytest.mark.asyncio
async def test_signal_unknown_is_noop():
    reg = AgentRunRegistry()
    reg.signal_cancel("nope")  # must not raise


@pytest.mark.asyncio
async def test_pause_resume_event_round_trip():
    reg = AgentRunRegistry()
    reg.register("run_1")
    pause_event = reg.pause_event("run_1")
    assert pause_event is not None
    assert not pause_event.is_set()
    reg.signal_pause("run_1")
    assert pause_event.is_set()
    reg.signal_resume("run_1")
    assert not pause_event.is_set()


@pytest.mark.asyncio
async def test_unregister_clears_entries():
    reg = AgentRunRegistry()
    reg.register("run_1")
    reg.unregister("run_1")
    assert reg.cancel_event("run_1") is None
