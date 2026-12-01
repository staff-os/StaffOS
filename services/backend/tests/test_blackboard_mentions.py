from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.api.blackboard import _notify_post_audience
from app.services.runtime.messaging.ingestion.system import build_system_envelope


@pytest.mark.asyncio
async def test_notify_post_audience_targets_mentioned_agents():
    mentions = [
        SimpleNamespace(type="agent", id="inst-001"),
        SimpleNamespace(type="human", id="user-001"),
        SimpleNamespace(type="agent", id="inst-002"),
    ]

    with (
        patch(
            "app.services.collaboration_service.send_system_message_to_agents",
            new_callable=AsyncMock,
        ) as mock_send,
        patch(
            "app.api.workspaces._get_all_workspace_agent_ids",
            new_callable=AsyncMock,
            return_value=[],
        ),
    ):
        await _notify_post_audience(
            "ws-001",
            mentions,
            "human",
            "user-001",
            "Alice",
            "post-001",
            "Sprint Planning",
            "post",
            AsyncMock(),
        )

    mock_send.assert_awaited_once()
    args, kwargs = mock_send.await_args
    assert args[0] == "ws-001"
    assert args[1] == ["inst-001", "inst-002"]
    assert args[2] == (
        'Alice mentioned you in a blackboard post "Sprint Planning" (post_id: post-001). '
        'Reply in the blackboard thread with the staffos_blackboard tool '
        'using action "reply_post" and this post_id. Do not reply in chat.'
    )
    assert kwargs["mention_targets"] == ["inst-001", "inst-002"]


@pytest.mark.asyncio
async def test_notify_post_audience_broadcasts_to_topology_audience_without_mentions():
    """无 @mention 时，仍向工作区内的活跃 AI 员工广播黑板新动态。"""

    with (
        patch(
            "app.services.collaboration_service.send_system_message_to_agents",
            new_callable=AsyncMock,
        ) as mock_send,
        patch(
            "app.api.workspaces._get_all_workspace_agent_ids",
            new_callable=AsyncMock,
            return_value=["inst-A", "inst-B"],
        ),
    ):
        await _notify_post_audience(
            "ws-001",
            [],
            "human",
            "user-001",
            "Alice",
            "post-001",
            "Sprint Planning",
            "post",
            AsyncMock(),
        )

    mock_send.assert_awaited_once()
    args, kwargs = mock_send.await_args
    assert args[0] == "ws-001"
    assert args[1] == ["inst-A", "inst-B"]
    assert "posted a new blackboard post" in args[2]
    assert "post-001" in args[2]
    # 广播消息须带 "__all__" 哨兵，避免 TunnelAdapter 以 "无@" 为由静默丢弃
    assert kwargs["mention_targets"] == ["__all__"]


@pytest.mark.asyncio
async def test_notify_post_audience_combines_mention_and_broadcast():
    """显式 @mention 的发"被提及"消息，剩余受众发"广播"消息，分别独立投递。"""

    mentions = [SimpleNamespace(type="agent", id="inst-001")]

    with (
        patch(
            "app.services.collaboration_service.send_system_message_to_agents",
            new_callable=AsyncMock,
        ) as mock_send,
        patch(
            "app.api.workspaces._get_all_workspace_agent_ids",
            new_callable=AsyncMock,
            return_value=["inst-001", "inst-002", "inst-003"],
        ),
    ):
        await _notify_post_audience(
            "ws-001",
            mentions,
            "human",
            "user-001",
            "Alice",
            "post-001",
            "Sprint",
            "post",
            AsyncMock(),
        )

    assert mock_send.await_count == 2
    calls = mock_send.await_args_list

    assert calls[0].args[1] == ["inst-001"]
    assert "mentioned you" in calls[0].args[2]
    assert calls[0].kwargs["mention_targets"] == ["inst-001"]

    assert calls[1].args[1] == ["inst-002", "inst-003"]
    assert "posted a new blackboard" in calls[1].args[2]
    assert calls[1].kwargs["mention_targets"] == ["__all__"]


@pytest.mark.asyncio
async def test_notify_post_audience_excludes_agent_author_from_broadcast():
    """发帖人是 AI 时，应将其从广播受众中剔除，避免自答自。"""

    with (
        patch(
            "app.services.collaboration_service.send_system_message_to_agents",
            new_callable=AsyncMock,
        ) as mock_send,
        patch(
            "app.api.workspaces._get_all_workspace_agent_ids",
            new_callable=AsyncMock,
            return_value=["inst-self", "inst-other"],
        ),
    ):
        await _notify_post_audience(
            "ws-001",
            [],
            "agent",
            "inst-self",
            "BotA",
            "post-001",
            "Title",
            "post",
            AsyncMock(),
        )

    mock_send.assert_awaited_once()
    args, _kwargs = mock_send.await_args
    assert args[1] == ["inst-other"]


@pytest.mark.asyncio
async def test_notify_post_audience_skips_when_no_targets():
    """无 @mention 且工作区没有活跃 AI 员工时，不发送任何消息。"""

    mentions = [SimpleNamespace(type="human", id="user-001")]

    with (
        patch(
            "app.services.collaboration_service.send_system_message_to_agents",
            new_callable=AsyncMock,
        ) as mock_send,
        patch(
            "app.api.workspaces._get_all_workspace_agent_ids",
            new_callable=AsyncMock,
            return_value=[],
        ),
    ):
        await _notify_post_audience(
            "ws-001",
            mentions,
            "human",
            "user-001",
            "Alice",
            "post-001",
            "Sprint Planning",
            "reply",
            AsyncMock(),
        )

    mock_send.assert_not_awaited()


def test_build_system_envelope_keeps_mention_targets():
    envelope = build_system_envelope(
        workspace_id="ws-001",
        content="hello",
        targets=["inst-001", "inst-002"],
        mention_targets=["inst-001", "inst-002"],
    )

    assert envelope.data is not None
    assert envelope.data.routing.targets == ["inst-001", "inst-002"]
    assert envelope.data.extensions["mention_targets"] == ["inst-001", "inst-002"]
