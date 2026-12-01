"""CircuitBreakerMiddleware — per-node circuit breaker protecting against cascading failures.

Circuit breaker state is kept in-process memory. On restart all circuits reset to closed.
This is acceptable because circuit breaker state is inherently short-lived runtime state.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.runtime.messaging.pipeline import MessageMiddleware, NextFn, PipelineContext

logger = logging.getLogger(__name__)

FAILURE_THRESHOLD = 3
RECOVERY_TIMEOUT_S = 30
HALF_OPEN_MAX_PROBES = 1


@dataclass
class CircuitBreakerState:
    """In-memory circuit breaker state for a single node."""

    node_id: str
    workspace_id: str
    state: str = "closed"
    failure_count: int = 0
    success_count: int = 0
    last_failure_at: datetime | None = None
    last_success_at: datetime | None = None
    opened_at: datetime | None = None
    half_open_at: datetime | None = None


# Module-level registry: key = f"{workspace_id}:{node_id}"
_circuit_registry: dict[str, CircuitBreakerState] = {}


def _key(workspace_id: str, node_id: str) -> str:
    return f"{workspace_id}:{node_id}"


def get_circuit_state(
    node_id: str, workspace_id: str,
) -> CircuitBreakerState | None:
    return _circuit_registry.get(_key(workspace_id, node_id))


def get_or_create_circuit(
    node_id: str, workspace_id: str,
) -> CircuitBreakerState:
    k = _key(workspace_id, node_id)
    cs = _circuit_registry.get(k)
    if cs:
        return cs
    cs = CircuitBreakerState(node_id=node_id, workspace_id=workspace_id)
    _circuit_registry[k] = cs
    return cs


def list_circuit_states(workspace_id: str) -> list[CircuitBreakerState]:
    """Return all circuit states for a workspace."""
    return [
        cs for cs in _circuit_registry.values()
        if cs.workspace_id == workspace_id
    ]


async def _recover_dead_letters(
    db: AsyncSession, node_id: str, workspace_id: str,
) -> None:
    """Re-enqueue recoverable dead letters when a circuit breaker closes."""
    try:
        from sqlalchemy import select

        from app.models.base import not_deleted
        from app.models.dead_letter import DeadLetter
        from app.models.message_queue import MessageQueueItem

        result = await db.execute(
            select(DeadLetter).where(
                DeadLetter.target_node_id == node_id,
                DeadLetter.workspace_id == workspace_id,
                DeadLetter.recoverable.is_(True),
                DeadLetter.recovered_at.is_(None),
                not_deleted(DeadLetter),
            )
        )
        dead_letters = result.scalars().all()
        for dl in dead_letters:
            new_item = MessageQueueItem(
                target_node_id=dl.target_node_id,
                workspace_id=dl.workspace_id,
                priority=dl.original_priority,
                status="pending",
                envelope=dl.envelope,
                attempt_count=0,
            )
            db.add(new_item)
            dl.recovered_at = datetime.now(timezone.utc)
            dl.recovered_by = "circuit_breaker_auto"
        if dead_letters:
            logger.info(
                "Auto-recovered %d dead letters for node %s (circuit closed)",
                len(dead_letters), node_id,
            )
    except Exception as e:
        logger.warning("Failed to auto-recover dead letters: %s", e)


async def record_success(
    db: AsyncSession | None, node_id: str, workspace_id: str,
) -> None:
    cs = get_or_create_circuit(node_id, workspace_id)
    cs.success_count += 1
    cs.last_success_at = datetime.now(timezone.utc)

    if cs.state == "half_open":
        cs.state = "closed"
        cs.failure_count = 0
        logger.info("Circuit closed for node %s in workspace %s", node_id, workspace_id)
        if db is not None:
            await _recover_dead_letters(db, node_id, workspace_id)


async def record_failure(
    db: AsyncSession | None, node_id: str, workspace_id: str,
) -> str:
    cs = get_or_create_circuit(node_id, workspace_id)
    cs.failure_count += 1
    cs.last_failure_at = datetime.now(timezone.utc)

    if cs.state == "closed" and cs.failure_count >= FAILURE_THRESHOLD:
        cs.state = "open"
        cs.opened_at = datetime.now(timezone.utc)
        logger.warning("Circuit opened for node %s in workspace %s", node_id, workspace_id)
    elif cs.state == "half_open":
        cs.state = "open"
        cs.opened_at = datetime.now(timezone.utc)
        logger.warning("Circuit re-opened for node %s in workspace %s", node_id, workspace_id)

    return cs.state


def should_allow_request(cs: CircuitBreakerState) -> bool:
    if cs.state == "closed":
        return True
    if cs.state == "open":
        if cs.opened_at:
            elapsed = (datetime.now(timezone.utc) - cs.opened_at).total_seconds()
            if elapsed >= RECOVERY_TIMEOUT_S:
                return True
        return False
    if cs.state == "half_open":
        return True
    return False


async def try_half_open(
    node_id: str, workspace_id: str,
) -> bool:
    cs = get_or_create_circuit(node_id, workspace_id)
    if cs.state == "open" and cs.opened_at:
        elapsed = (datetime.now(timezone.utc) - cs.opened_at).total_seconds()
        if elapsed >= RECOVERY_TIMEOUT_S:
            cs.state = "half_open"
            cs.half_open_at = datetime.now(timezone.utc)
            logger.info("Circuit half-open for node %s in workspace %s", node_id, workspace_id)
            return True
    return False


class CircuitBreakerMiddleware(MessageMiddleware):
    """Filter out targets whose circuit breaker is OPEN; allow HALF_OPEN probes."""

    async def process(self, ctx: PipelineContext, next_fn: NextFn) -> None:
        plan = ctx.delivery_plan

        if plan is None or not plan.resolved_targets:
            await next_fn(ctx)
            return

        allowed: list = []
        for target in plan.resolved_targets:
            cs = get_circuit_state(target.node_id, ctx.workspace_id)
            if cs is None or should_allow_request(cs):
                if cs and cs.state == "open":
                    await try_half_open(target.node_id, ctx.workspace_id)
                allowed.append(target)
            else:
                logger.info(
                    "CircuitBreaker: skipping target %s (state=%s)",
                    target.node_id, cs.state,
                )

        plan.resolved_targets = allowed
        await next_fn(ctx)
