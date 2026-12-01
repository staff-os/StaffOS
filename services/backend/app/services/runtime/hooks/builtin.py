"""Built-in hooks registered during application startup."""

from __future__ import annotations

import logging

from app.services.runtime.hooks.manager import node_hook_manager

logger = logging.getLogger(__name__)


async def _on_node_join(**kwargs) -> None:
    node_id = kwargs.get("node_id", "")
    node_type = kwargs.get("node_type", "")
    workspace_id = kwargs.get("workspace_id", "")
    logger.info(
        "Node joined: type=%s id=%s workspace=%s",
        node_type, node_id, workspace_id,
    )

    if node_id and workspace_id:
        try:
            from app.core.deps import async_session_factory
            from app.services.runtime.messaging.queue import dequeue

            async with async_session_factory() as db:
                pending = await dequeue(db, target_node_id=node_id, batch_size=50)
                if pending:
                    logger.info(
                        "Dequeued %d pending messages for node %s",
                        len(pending), node_id,
                    )
        except Exception as e:
            logger.exception("Failed to dequeue messages for node %s: %s", node_id, e)


async def register_all_hooks() -> None:
    """Register all built-in hooks."""
    await node_hook_manager.register("node:join", _on_node_join)
    logger.info("Built-in hooks registered")
