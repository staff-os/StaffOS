"""Process-local registry of run_id -> asyncio Events for cancel / pause control.

The registry lives in process memory only — P1 assumes a single API worker per
SSE stream. P2+ may need to externalize (Redis pub/sub) when we scale beyond one
worker, but P1's blast radius is small enough not to require it yet.
"""
from __future__ import annotations

import asyncio


class AgentRunRegistry:
    def __init__(self) -> None:
        self._cancel: dict[str, asyncio.Event] = {}
        self._pause: dict[str, asyncio.Event] = {}
        # run_id -> (instance_id, request_id): lets abort_run forward a
        # CHAT_CANCEL over the tunnel to the exact in-flight chat request so the
        # upstream OpenClaw agent run is actually stopped (not just the local
        # SSE forwarding). Bound once the tunnel chat request is dispatched.
        self._requests: dict[str, tuple[str, str]] = {}

    def register(self, run_id: str) -> asyncio.Event:
        cancel = asyncio.Event()
        pause = asyncio.Event()
        self._cancel[run_id] = cancel
        self._pause[run_id] = pause
        return cancel

    def unregister(self, run_id: str) -> None:
        self._cancel.pop(run_id, None)
        self._pause.pop(run_id, None)
        self._requests.pop(run_id, None)

    def bind_request(self, run_id: str, instance_id: str, request_id: str) -> None:
        """Bind a run to the tunnel chat request carrying it, for cancellation."""
        self._requests[run_id] = (instance_id, request_id)

    def get_request(self, run_id: str) -> tuple[str, str] | None:
        return self._requests.get(run_id)

    def cancel_event(self, run_id: str) -> asyncio.Event | None:
        return self._cancel.get(run_id)

    def pause_event(self, run_id: str) -> asyncio.Event | None:
        return self._pause.get(run_id)

    def signal_cancel(self, run_id: str) -> bool:
        ev = self._cancel.get(run_id)
        if ev is None:
            return False
        ev.set()
        return True

    def signal_pause(self, run_id: str) -> bool:
        ev = self._pause.get(run_id)
        if ev is None:
            return False
        ev.set()
        return True

    def signal_resume(self, run_id: str) -> bool:
        ev = self._pause.get(run_id)
        if ev is None:
            return False
        ev.clear()
        return True


# Module-level singleton; the FastAPI app holds exactly one instance.
agent_run_registry = AgentRunRegistry()
