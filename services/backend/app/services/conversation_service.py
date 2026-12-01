"""Conversation service — 群聊会话管理。

会话由工作区显式管理。
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import not_deleted
from app.models.conversation import Conversation

logger = logging.getLogger(__name__)


async def sync_conversations_from_topology(
    workspace_id: str, db: AsyncSession,
) -> list[Conversation]:
    """保留旧调用入口，会话由工作区显式管理。"""
    logger.info("无需同步工作区会话")
    return []


async def sync_conversations_and_notify_topology(
    workspace_id: str, db: AsyncSession,
) -> list[Conversation]:
    conversations = await sync_conversations_from_topology(workspace_id, db)
    from app.services.runtime.pg_notify import PGNotifyService

    await PGNotifyService.notify_topology_changed(db, workspace_id)
    return conversations


async def get_blackboard_conversation(
    workspace_id: str, db: AsyncSession,
) -> Conversation | None:
    result = await db.execute(
        select(Conversation).where(
            Conversation.workspace_id == workspace_id,
            Conversation.is_blackboard_group.is_(True),
            not_deleted(Conversation),
        ).limit(1)
    )
    return result.scalar_one_or_none()


async def list_conversations(
    workspace_id: str, db: AsyncSession,
) -> list[Conversation]:
    result = await db.execute(
        select(Conversation).where(
            Conversation.workspace_id == workspace_id,
            not_deleted(Conversation),
        ).order_by(
            Conversation.is_blackboard_group.desc(),
            Conversation.last_message_at.desc().nulls_last(),
        )
    )
    return list(result.scalars().all())


async def resolve_conversation_for_message(
    workspace_id: str,
    sender_id: str,
    target_id: str,
    db: AsyncSession,
    *,
    inherited_conversation_id: str | None = None,
) -> str | None:
    """Determine which conversation a message belongs to.

    Priority:
    1. inherited_conversation_id if target is a member of that conversation
    2. Common conversation between sender and target (tiebreaker: blackboard first, then most recent)
    3. Target's conversation (cross-group delegation)
    4. Fallback to blackboard conversation
    """
    all_convs_q = await db.execute(
        select(Conversation).where(
            Conversation.workspace_id == workspace_id,
            not_deleted(Conversation),
        )
    )
    all_convs = list(all_convs_q.scalars().all())

    sender_convs: list[Conversation] = []
    target_convs: list[Conversation] = []
    blackboard_conv: Conversation | None = None

    for conv in all_convs:
        members = conv.member_node_ids or []
        if sender_id in members:
            sender_convs.append(conv)
        if target_id in members:
            target_convs.append(conv)
        if conv.is_blackboard_group:
            blackboard_conv = conv

    if inherited_conversation_id:
        for conv in target_convs:
            if conv.id == inherited_conversation_id:
                return conv.id

    sender_conv_ids = {c.id for c in sender_convs}
    common = [c for c in target_convs if c.id in sender_conv_ids]

    if common:
        common.sort(key=lambda c: (
            not c.is_blackboard_group,
            c.last_message_at is None,
            c.last_message_at,
        ), reverse=False)
        best = min(common, key=lambda c: (
            not c.is_blackboard_group,
            c.last_message_at is None,
        ))
        return best.id

    if target_convs:
        target_convs.sort(key=lambda c: (
            not c.is_blackboard_group,
            c.last_message_at is None,
        ))
        return target_convs[0].id

    if blackboard_conv:
        return blackboard_conv.id

    return None


async def get_conversation_members(
    conversation_id: str, db: AsyncSession,
) -> list[str]:
    result = await db.execute(
        select(Conversation).where(
            Conversation.id == conversation_id,
            not_deleted(Conversation),
        ).limit(1)
    )
    conv = result.scalar_one_or_none()
    if conv is None:
        return []
    return conv.member_node_ids or []
