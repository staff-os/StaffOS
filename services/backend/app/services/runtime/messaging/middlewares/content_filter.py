"""ContentFilterMiddleware — content compliance filtering.

Currently a no-op content filter. Can be extended to add
actual content policy checks (PII, sensitive keywords, regulatory compliance).
"""

from __future__ import annotations

import logging

from app.services.runtime.messaging.pipeline import MessageMiddleware, NextFn, PipelineContext

logger = logging.getLogger(__name__)


class ContentFilterMiddleware(MessageMiddleware):
    """No-op content filter. Can be extended via hook registration."""

    async def process(self, ctx: PipelineContext, next_fn: NextFn) -> None:
        await next_fn(ctx)
