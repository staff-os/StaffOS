"""Data migration: old tables -> node_cards.

DEPRECATED: The old workspace tables (corridor_hexes, human_hexes,
hex_connections) have been dropped. This module is kept as an empty stub for import
compatibility. All migration functions are no-ops.
"""

import logging

logger = logging.getLogger(__name__)


async def migrate_workspace_agents(db) -> int:
    """No-op — tables dropped."""
    return 0


async def migrate_human_hexes(db) -> int:
    """No-op — tables dropped."""
    return 0


async def migrate_corridor_hexes(db) -> int:
    """No-op — tables dropped."""
    return 0


async def run_all_migrations(db) -> None:
    """No-op — all source and target tables have been dropped."""
    logger.info("No runtime data updates are pending")
