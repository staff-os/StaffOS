"""RoutingMiddleware — generates a DeliveryPlan for workspace message delivery.

Topology system has been removed. All agents in a workspace are reachable
from any sender (no BFS/hex-grid routing). Broadcast targets are resolved
by querying NodeCard entries directly.
"""

from __future__ import annotations

import logging

from sqlalchemy import case, or_, select

from app.models.base import not_deleted
from app.models.node_card import NodeCard
from app.services.runtime.messaging.delivery_plan import DeliveryPlan, DeliveryTarget
from app.services.runtime.messaging.pipeline import MessageMiddleware, NextFn, PipelineContext

logger = logging.getLogger(__name__)


async def _resolve_targets_by_name(
    names: list[str], workspace_id: str, db,
) -> list[DeliveryTarget]:
    """Resolve target names (display_name or node_id) to DeliveryTarget objects."""
    targets: list[DeliveryTarget] = []
    seen_ids: set[str] = set()
    for name in names:
        stmt = (
            select(NodeCard)
            .where(
                NodeCard.workspace_id == workspace_id,
                not_deleted(NodeCard),
                or_(NodeCard.name == name, NodeCard.node_id == name),
            )
            .order_by(
                case((NodeCard.node_id == name, 0), else_=1),
                NodeCard.created_at.desc(),
            )
        )
        result = await db.execute(stmt)
        card = result.scalars().first()
        if card is None:
            logger.warning("Routing: target '%s' not found in workspace %s", name, workspace_id)
            continue
        if card.node_id in seen_ids:
            continue
        seen_ids.add(card.node_id)

        targets.append(DeliveryTarget(
            node_id=card.node_id,
            node_type=card.node_type,
            transport="",
        ))
    return targets


async def _resolve_broadcast(
    workspace_id: str, db, *, sender_id: str = "", sender_type: str = "",
    max_hops: int = 0, visited: list[str] | None = None,
) -> list[DeliveryTarget]:
    """列出当前工作区的 AI 员工卡片。"""
    result = await db.execute(
        select(NodeCard).where(
            NodeCard.workspace_id == workspace_id,
            NodeCard.node_type == "agent",
            not_deleted(NodeCard),
        )
    )
    targets: list[DeliveryTarget] = []
    seen: set[str] = set()
    for card in result.scalars().all():
        if card.node_id in seen:
            continue
        seen.add(card.node_id)
        targets.append(DeliveryTarget(
            node_id=card.node_id,
            node_type=card.node_type,
            transport="",
        ))
    return targets


async def _resolve_anycast(
    workspace_id: str, db, *, sender_id: str = "", sender_type: str = "", max_hops: int = 0,
) -> list[DeliveryTarget]:
    """选择支持接收消息且负载最低的候选卡片。"""
    import random

    from app.services.runtime.messaging.queue import get_queue_depth

    candidates = await _resolve_broadcast(
        workspace_id, db, sender_id=sender_id, sender_type=sender_type, max_hops=max_hops,
    )
    if not candidates:
        return []

    scored: list[tuple[int, DeliveryTarget]] = []
    for t in candidates:
        depth = await get_queue_depth(db, t.node_id)
        scored.append((depth, t))

    min_depth = min(d for d, _ in scored)
    best = [t for d, t in scored if d == min_depth]
    return [random.choice(best)]


async def _apply_semantic_scoring(
    targets: list[DeliveryTarget],
    content: str,
    workspace_id: str,
    db,
) -> list[DeliveryTarget]:
    """Score and sort targets by relevance using semantic similarity.

    语义分用能力画像（自述 + 关键词）与消息内容的词覆盖率，画像缺失时回落
    NodeCard 的描述与标签。分词走 ``text_match``（CJK bigram），与智能体分诊、
    知识库检索同一套实现。
    """
    if not content or len(targets) <= 1:
        return targets

    from app.models.agent_capability_profile import AgentCapabilityProfile
    from app.services import text_match

    node_ids = [t.node_id for t in targets]

    profile_rows = (await db.execute(
        select(
            AgentCapabilityProfile.instance_id,
            AgentCapabilityProfile.summary,
            AgentCapabilityProfile.keywords,
        ).where(
            AgentCapabilityProfile.instance_id.in_(node_ids),
            not_deleted(AgentCapabilityProfile),
        )
    )).all()
    profile_text = {
        instance_id: " ".join([
            summary or "",
            " ".join(str(k) for k in (keywords or [])),
        ]).strip()
        for instance_id, summary, keywords in profile_rows
    }

    card_rows = (await db.execute(
        select(NodeCard.node_id, NodeCard.description, NodeCard.tags).where(
            NodeCard.node_id.in_(node_ids),
            NodeCard.workspace_id == workspace_id,
            not_deleted(NodeCard),
        )
    )).all()
    card_text = {
        node_id: f"{description or ''} {' '.join(str(t) for t in (tags or []))}".strip()
        for node_id, description, tags in card_rows
    }

    terms = text_match.tokenize(content)
    scored: list[tuple[float, DeliveryTarget]] = []
    for target in targets:
        node_text = profile_text.get(target.node_id) or card_text.get(target.node_id, "")
        semantic_score = text_match.coverage_score(node_text, terms)
        relevance = 0.6 + semantic_score * 0.4
        scored.append((relevance, target))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [t for _, t in scored]


class RoutingMiddleware(MessageMiddleware):
    async def process(self, ctx: PipelineContext, next_fn: NextFn) -> None:
        data = ctx.envelope.data
        if data is None:
            await next_fn(ctx)
            return

        db = ctx.db
        sender_id = data.sender.instance_id or data.sender.id
        max_hops = data.routing.ttl if data.routing.ttl > 0 else 0
        visited_list = data.routing.visited or []

        explicit_targets = data.routing.targets
        if not explicit_targets and data.routing.target:
            explicit_targets = [data.routing.target]

        routing_mode = data.routing.mode if hasattr(data.routing, "mode") and data.routing.mode else ""

        if explicit_targets:
            mode = "unicast" if len(explicit_targets) == 1 else "multicast"
            resolved: list[DeliveryTarget] = []
            if db is not None:
                resolved = await _resolve_targets_by_name(
                    explicit_targets, ctx.workspace_id, db,
                )
            ctx.delivery_plan = DeliveryPlan(
                targets=explicit_targets,
                resolved_targets=resolved,
                mode=mode,
                workspace_id=ctx.workspace_id,
            )
        elif routing_mode == "anycast" and db is not None:
            resolved = await _resolve_anycast(
                ctx.workspace_id, db, sender_id=sender_id,
                sender_type=data.sender.type, max_hops=max_hops,
            )
            resolved = [t for t in resolved if t.node_id != sender_id]
            from app.services.runtime.route_cache import route_table
            topo_version = route_table.get_version(ctx.workspace_id)
            ctx.delivery_plan = DeliveryPlan(
                targets=[],
                resolved_targets=resolved,
                mode="anycast",
                workspace_id=ctx.workspace_id,
                topology_version=topo_version,
            )
        else:
            from app.services.runtime.route_cache import route_table

            resolved = route_table.get(ctx.workspace_id, sender_id)
            if resolved is None and db is not None:
                resolved = await _resolve_broadcast(
                    ctx.workspace_id, db,
                    sender_id=sender_id, sender_type=data.sender.type,
                    max_hops=max_hops, visited=visited_list,
                )
                route_table.put(ctx.workspace_id, resolved, sender_id)
            resolved = resolved or []
            resolved = [t for t in resolved if t.node_id != sender_id]

            topo_version = route_table.get_version(ctx.workspace_id)
            ctx.delivery_plan = DeliveryPlan(
                targets=[],
                resolved_targets=resolved,
                mode="broadcast",
                workspace_id=ctx.workspace_id,
                topology_version=topo_version,
            )

        if ctx.delivery_plan.resolved_targets and db is not None:
            ctx.delivery_plan.resolved_targets = await _apply_semantic_scoring(
                ctx.delivery_plan.resolved_targets,
                ctx.envelope.data.content if ctx.envelope.data else "",
                ctx.workspace_id,
                db,
            )

            ctx.delivery_plan.resolved_targets = await self._apply_backpressure(
                ctx.delivery_plan.resolved_targets, data.priority, db,
            )

        ctx.extra["backpressure_dropped"] = ctx.extra.get("backpressure_dropped", [])
        ctx.extra["hooks_to_fire"] = []

        logger.debug(
            "Routing: mode=%s resolved=%d targets for envelope %s (hooks=%d)",
            ctx.delivery_plan.mode,
            len(ctx.delivery_plan.resolved_targets),
            ctx.envelope.id,
            len(ctx.extra.get("hooks_to_fire", [])),
        )

        await next_fn(ctx)

    @staticmethod
    async def _apply_backpressure(
        targets: list[DeliveryTarget],
        msg_priority,
        db,
    ) -> list[DeliveryTarget]:
        from app.services.runtime.messaging.envelope import Priority
        from app.services.runtime.messaging.queue import get_backpressure_level, get_queue_depth

        kept: list[DeliveryTarget] = []
        for t in targets:
            depth = await get_queue_depth(db, t.node_id)
            level = get_backpressure_level(depth)

            if level == "FULL":
                kept.append(t)
            elif level == "NORMAL_ONLY":
                if msg_priority != Priority.BACKGROUND:
                    kept.append(t)
            elif level == "CRITICAL_ONLY":
                if msg_priority == Priority.CRITICAL:
                    kept.append(t)
        return kept

    @staticmethod
    async def _filter_unicast_by_topology(
        resolved: list[DeliveryTarget],
        workspace_id: str,
        data,
        db,
    ) -> list[DeliveryTarget]:
        return resolved
