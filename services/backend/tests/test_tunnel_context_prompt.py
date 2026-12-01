"""TunnelAdapter._do_deliver 上下文注入测试。

验证消息投递时 build_context_prompt 收到正确的 workspace_name、members、recent_messages，
而非修复前的空值。
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.runtime.messaging.envelope import (
    IntentType,
    MessageData,
    MessageEnvelope,
    MessageSender,
    SenderType,
)
from app.services.tunnel.adapter import TunnelAdapter
from app.services.tunnel.protocol import TunnelMessageType

WORKSPACE_ID = "ws-001"
TARGET_NODE_ID = "inst-001"
AGENT_NAME = "Alice"


def _make_envelope(
    mention_targets: list[str] | None = None,
    content: str = "hello",
) -> MessageEnvelope:
    return MessageEnvelope(
        workspaceid=WORKSPACE_ID,
        data=MessageData(
            sender=MessageSender(id="user-001", type=SenderType.USER, name="Admin"),
            intent=IntentType.CHAT,
            content=content,
            extensions={"mention_targets": mention_targets or []},
        ),
    )


def _make_fake_message(
    sender_id: str = "inst-002",
    sender_name: str = "Bob",
    content: str = "hi there",
) -> MagicMock:
    msg = MagicMock()
    msg.sender_id = sender_id
    msg.sender_name = sender_name
    msg.content = content
    msg.created_at = datetime(2026, 3, 17, 10, 0, 0, tzinfo=timezone.utc)
    msg.attachments = None
    return msg


@pytest.fixture(autouse=True)
def _isolate_delivery_side_effects():
    """隔离 _do_deliver 中与上下文 prompt 无关的副作用（用例里显式 patch 的会覆盖这里）：

    - 记忆上下文：走远端文件系统、也会用到 db，置空，免得占用按顺序排好的 db.execute 结果
    - 回复落库：用独立会话写 workspace_messages，测试库里没有对应 workspace，换成假会话
    """
    @asynccontextmanager
    async def _fake_session_factory():
        # guard-ignore: no-new-test-mock -- boundary: 回复落库的独立会话，与本文件验证的 prompt 无关
        yield AsyncMock()

    with patch(
        "app.services.memory_service.build_memory_context",
        new_callable=AsyncMock,
        return_value="",
    ), patch(
        "app.core.deps.async_session_factory",
        side_effect=_fake_session_factory,
    ), patch(
        "app.services.workspace_message_service.record_message",
        new_callable=AsyncMock,
        # guard-ignore: no-new-test-mock -- boundary: 只需一个带 id 的落库结果占位
        return_value=MagicMock(id="msg-001"),
    ):
        yield


def _make_db_mock(
    workspace_name: str | None = "Dev Office",
    members_rows: list[tuple[str, str]] | None = None,
) -> AsyncMock:
    """Build an AsyncMock for db.execute that returns appropriate results
    based on call order inside _do_deliver."""

    if members_rows is None:
        members_rows = [("agent", AGENT_NAME), ("agent", "Bob"), ("human", "Admin")]

    card_mock = MagicMock()
    card_mock.name = AGENT_NAME
    card_result = MagicMock()
    card_result.scalar_one_or_none.return_value = card_mock

    inst_mock = MagicMock()
    inst_mock.name = AGENT_NAME
    inst_result = MagicMock()
    inst_result.scalar_one_or_none.return_value = inst_mock

    # _fetch_workspace_context 取的是 (name, coordinator_instance_id) 这一行。
    ws_result = MagicMock()
    ws_result.first.return_value = (
        (workspace_name, None) if workspace_name is not None else None
    )

    members_result = MagicMock()
    members_result.all.return_value = members_rows

    # fetch_agent_kbs 的那次查询：没关联知识库时返回空行集。
    kbs_result = MagicMock()
    kbs_result.all.return_value = []

    db = AsyncMock()
    db.execute = AsyncMock(
        side_effect=[card_result, inst_result, ws_result, members_result, kbs_result]
    )
    return db


@pytest.mark.asyncio
async def test_context_prompt_receives_workspace_name():
    """workspace_name 应从数据库查询获得，而非空字符串。"""
    db = _make_db_mock(workspace_name="Dev Office")
    envelope = _make_envelope(mention_targets=[TARGET_NODE_ID])
    adapter = TunnelAdapter()

    with patch(
        "app.services.workspace_message_service.get_recent_messages",
        new_callable=AsyncMock,
        return_value=[],
    ), patch(
        "app.services.workspace_message_service.build_context_prompt",
        return_value="mocked prompt",
    ) as mock_build, patch.object(
        adapter, "send_chat_request", new_callable=AsyncMock,
        return_value=_fake_stream("ok"),
    ), patch("app.api.workspaces.broadcast_event"):
        await adapter._do_deliver(envelope, TARGET_NODE_ID, WORKSPACE_ID, db, time.monotonic())

    mock_build.assert_called_once()
    _, call_kwargs = mock_build.call_args
    assert call_kwargs["workspace_name"] == "Dev Office"


@pytest.mark.asyncio
async def test_context_prompt_receives_members():
    """members 应包含 agent 和 human 类型的节点卡片。"""
    members_rows = [("agent", "Alice"), ("agent", "Bob"), ("human", "Admin")]
    db = _make_db_mock(members_rows=members_rows)
    envelope = _make_envelope(mention_targets=[TARGET_NODE_ID])
    adapter = TunnelAdapter()

    with patch(
        "app.services.workspace_message_service.get_recent_messages",
        new_callable=AsyncMock,
        return_value=[],
    ), patch(
        "app.services.workspace_message_service.build_context_prompt",
        return_value="mocked prompt",
    ) as mock_build, patch.object(
        adapter, "send_chat_request", new_callable=AsyncMock,
        return_value=_fake_stream("ok"),
    ), patch("app.api.workspaces.broadcast_event"):
        await adapter._do_deliver(envelope, TARGET_NODE_ID, WORKSPACE_ID, db, time.monotonic())

    _, call_kwargs = mock_build.call_args
    members_arg = call_kwargs["members"]
    assert len(members_arg) == 3
    assert {"type": "agent", "name": "Alice"} in members_arg
    assert {"type": "human", "name": "Admin"} in members_arg


@pytest.mark.asyncio
async def test_context_prompt_receives_recent_messages():
    """recent_messages 应传入 get_recent_messages 的返回值。"""
    fake_msgs = [_make_fake_message(), _make_fake_message(sender_name="Charlie")]
    db = _make_db_mock()
    envelope = _make_envelope(mention_targets=[TARGET_NODE_ID])
    adapter = TunnelAdapter()

    with patch(
        "app.services.workspace_message_service.get_recent_messages",
        new_callable=AsyncMock,
        return_value=fake_msgs,
    ), patch(
        "app.services.workspace_message_service.build_context_prompt",
        return_value="mocked prompt",
    ) as mock_build, patch.object(
        adapter, "send_chat_request", new_callable=AsyncMock,
        return_value=_fake_stream("ok"),
    ), patch("app.api.workspaces.broadcast_event"):
        await adapter._do_deliver(envelope, TARGET_NODE_ID, WORKSPACE_ID, db, time.monotonic())

    _, call_kwargs = mock_build.call_args
    assert call_kwargs["recent_messages"] is fake_msgs


@pytest.mark.asyncio
async def test_workspace_not_found_falls_back_to_empty():
    """workspace 不存在时 workspace_name 应回退为空字符串。"""
    db = _make_db_mock(workspace_name=None)
    envelope = _make_envelope(mention_targets=[TARGET_NODE_ID])
    adapter = TunnelAdapter()

    with patch(
        "app.services.workspace_message_service.get_recent_messages",
        new_callable=AsyncMock,
        return_value=[],
    ), patch(
        "app.services.workspace_message_service.build_context_prompt",
        return_value="mocked prompt",
    ) as mock_build, patch.object(
        adapter, "send_chat_request", new_callable=AsyncMock,
        return_value=_fake_stream("ok"),
    ), patch("app.api.workspaces.broadcast_event"):
        await adapter._do_deliver(envelope, TARGET_NODE_ID, WORKSPACE_ID, db, time.monotonic())

    _, call_kwargs = mock_build.call_args
    assert call_kwargs["workspace_name"] == ""


@pytest.mark.asyncio
async def test_no_reply_path_also_gets_context():
    """未被 @mention 时走 no_reply 路径，但 context prompt 仍应包含完整上下文。"""
    db = _make_db_mock(workspace_name="Dev Office")
    envelope = _make_envelope(mention_targets=[])
    adapter = TunnelAdapter()

    with patch(
        "app.services.workspace_message_service.get_recent_messages",
        new_callable=AsyncMock,
        return_value=[_make_fake_message()],
    ), patch(
        "app.services.workspace_message_service.build_context_prompt",
        return_value="mocked prompt",
    ) as mock_build, patch.object(
        adapter, "send_chat_request", new_callable=AsyncMock,
        return_value=_fake_stream(""),
    ), patch("app.api.workspaces.broadcast_event"):
        result = await adapter._do_deliver(
            envelope, TARGET_NODE_ID, WORKSPACE_ID, db, time.monotonic(),
        )

    assert result.success is True
    assert result.extra.get("no_reply") is True
    mock_build.assert_called_once()
    _, call_kwargs = mock_build.call_args
    assert call_kwargs["workspace_name"] == "Dev Office"
    assert len(call_kwargs["members"]) == 3
    assert len(call_kwargs["recent_messages"]) == 1


@pytest.mark.asyncio
async def test_single_agent_workspace_without_mention_still_replies():
    """单 agent 工作区未 @mention 时也应允许正常回复。"""
    db = _make_db_mock(
        workspace_name="Solo Office",
        members_rows=[("agent", AGENT_NAME), ("human", "Admin")],
    )
    envelope = _make_envelope(mention_targets=[])
    adapter = TunnelAdapter()
    save_db = AsyncMock()

    @asynccontextmanager
    async def _fake_session_factory():
        yield save_db

    with patch(
        "app.services.workspace_message_service.get_recent_messages",
        new_callable=AsyncMock,
        return_value=[],
    ), patch(
        "app.services.workspace_message_service.build_context_prompt",
        return_value="mocked prompt",
    ), patch.object(
        adapter, "send_chat_request", new_callable=AsyncMock,
        return_value=_fake_tunnel_stream("ok"),
    ) as mock_send, patch(
        "app.core.deps.async_session_factory",
        side_effect=_fake_session_factory,
    ), patch(
        "app.services.workspace_message_service.record_message",
        new_callable=AsyncMock,
        return_value=MagicMock(id="msg-001"),
    ), patch("app.api.workspaces.broadcast_event"):
        result = await adapter._do_deliver(
            envelope, TARGET_NODE_ID, WORKSPACE_ID, db, time.monotonic(),
        )

    assert result.success is True
    assert result.extra.get("no_reply") is not True
    _, call_kwargs = mock_send.call_args
    assert call_kwargs.get("no_reply") is not True


@pytest.mark.asyncio
async def test_human_mention_receives_sanitized_response():
    db = _make_db_mock(
        workspace_name="Dev Office",
        members_rows=[("agent", AGENT_NAME), ("human", "Reviewer")],
    )
    envelope = _make_envelope(mention_targets=[TARGET_NODE_ID])
    adapter = TunnelAdapter()
    session_db = AsyncMock()
    human_hex = MagicMock()
    route_to_human = AsyncMock()

    @asynccontextmanager
    async def _fake_session_factory():
        yield session_db

    response = "<think>secret reasoning</think>\n你好 @Reviewer"

    with patch(
        "app.services.workspace_message_service.get_recent_messages",
        new_callable=AsyncMock,
        return_value=[],
    ), patch(
        "app.services.workspace_message_service.build_context_prompt",
        return_value="mocked prompt",
    ), patch.object(
        adapter, "send_chat_request", new_callable=AsyncMock,
        return_value=_fake_tunnel_stream(response),
    ), patch(
        "app.core.deps.async_session_factory",
        side_effect=_fake_session_factory,
    ), patch(
        "app.services.tunnel.adapter.get_collaboration_depth_limit",
        new_callable=AsyncMock,
        return_value=3,
    ), patch(
        "app.services.workspace_message_service.record_message",
        new_callable=AsyncMock,
        return_value=MagicMock(id="msg-001"),
    ), patch(
        "app.services.collaboration_service._find_human_by_display_name",
        new_callable=AsyncMock,
        return_value=human_hex,
    ), patch(
        "app.services.collaboration_service._route_to_human",
        route_to_human,
    ), patch("app.api.workspaces.broadcast_event"):
        result = await adapter._do_deliver(
            envelope, TARGET_NODE_ID, WORKSPACE_ID, db, time.monotonic(),
        )

    assert result.success is True
    route_to_human.assert_awaited_once()
    routed_text = route_to_human.await_args.args[5]
    assert routed_text == "你好 @Reviewer"
    assert "secret reasoning" not in routed_text
    assert "<think>" not in routed_text


@pytest.mark.asyncio
async def test_node_card_not_found_returns_error():
    """目标 node_card 不存在时应直接返回失败，不执行上下文查询。"""
    db = AsyncMock()
    card_result = MagicMock()
    card_result.scalar_one_or_none.return_value = None
    db.execute = AsyncMock(return_value=card_result)

    envelope = _make_envelope(mention_targets=[TARGET_NODE_ID])
    adapter = TunnelAdapter()

    result = await adapter._do_deliver(
        envelope, TARGET_NODE_ID, WORKSPACE_ID, db, time.monotonic(),
    )

    assert result.success is False
    assert result.error == "node_card_not_found"
    assert db.execute.call_count == 1


def test_build_context_prompt_includes_own_messages():
    """build_context_prompt should include the agent's own messages, not filter them out."""
    from app.services.workspace_message_service import build_context_prompt

    own_msg = _make_fake_message(sender_id=TARGET_NODE_ID, sender_name=AGENT_NAME, content="my earlier reply")
    other_msg = _make_fake_message(sender_id="inst-002", sender_name="Bob", content="hello from bob")

    prompt = build_context_prompt(
        workspace_name="Test Office",
        agent_display_name=AGENT_NAME,
        current_instance_id=TARGET_NODE_ID,
        members=[{"type": "agent", "name": AGENT_NAME}, {"type": "agent", "name": "Bob"}],
        recent_messages=[other_msg, own_msg],
    )

    assert "my earlier reply" in prompt
    assert AGENT_NAME in prompt
    assert "hello from bob" in prompt


class _FakeChatStream:
    """模拟 send_chat_request 返回的 AsyncChatStream：带 request_id，可异步迭代隧道消息。"""

    def __init__(self, content: str):
        self.request_id = "req-test"
        self._messages = [
            MagicMock(type=TunnelMessageType.CHAT_RESPONSE_CHUNK, payload={"content": content}),
            MagicMock(type=TunnelMessageType.CHAT_RESPONSE_DONE, payload={}),
        ]

    async def __aiter__(self):
        for message in self._messages:
            yield message


def _fake_stream(content: str) -> _FakeChatStream:
    return _FakeChatStream(content)


def _fake_tunnel_stream(content: str) -> _FakeChatStream:
    return _FakeChatStream(content)
