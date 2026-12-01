from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.models.conversation import Conversation
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_message import WorkspaceMessage
from app.services.workspace_message_service import get_recent_messages, record_message
from tests.conftest import TEST_DATABASE_URL  # 受 TEST_DATABASE_URL 环境变量覆盖

engine = create_async_engine(TEST_DATABASE_URL, echo=False)
TestSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture(autouse=True)
async def require_test_db():
    try:
        async with engine.connect():
            yield
    except Exception:
        pytest.skip("PostgreSQL test database is not available")


@pytest.mark.asyncio
async def test_blackboard_conversation_history_includes_legacy_unscoped_messages():
    async with TestSessionLocal() as db:
        now = datetime.now(timezone.utc)
        user = User(id="user-conv-msg", name="Tester", username="tester-conv-msg")
        workspace = Workspace(
            id="ws-conv-msg",
            name="Workspace",
            description="",
            color="#111111",
            icon="bot",
            created_by=user.id,
        )
        blackboard = Conversation(
            id="conv-blackboard-msg",
            workspace_id=workspace.id,
            name="Blackboard",
            is_blackboard_group=True,
            member_node_ids=["agent-1", "agent-2"],
            member_hash="blackboard-hash",
        )
        normal = Conversation(
            id="conv-normal-msg",
            workspace_id=workspace.id,
            name="Normal",
            is_blackboard_group=False,
            member_node_ids=["agent-1", "agent-3"],
            member_hash="normal-hash",
        )
        db.add_all([user, workspace, blackboard, normal])
        # workspace_messages 与 workspaces 之间没有 relationship，UOW 无从推断
        # 刷写顺序，先把父行落库再加消息。
        await db.flush()
        db.add_all([
            WorkspaceMessage(
                id="msg-legacy",
                workspace_id=workspace.id,
                sender_type="agent",
                sender_id="agent-1",
                sender_name="Legacy",
                content="legacy hello",
                message_type="chat",
                created_at=now - timedelta(minutes=3),
            ),
            WorkspaceMessage(
                id="msg-blackboard",
                workspace_id=workspace.id,
                sender_type="agent",
                sender_id="agent-2",
                sender_name="Blackboard",
                content="blackboard hello",
                message_type="chat",
                conversation_id=blackboard.id,
                created_at=now - timedelta(minutes=2),
            ),
            WorkspaceMessage(
                id="msg-normal",
                workspace_id=workspace.id,
                sender_type="agent",
                sender_id="agent-3",
                sender_name="Normal",
                content="normal hello",
                message_type="chat",
                conversation_id=normal.id,
                created_at=now - timedelta(minutes=1),
            ),
        ])
        await db.commit()

        messages = await get_recent_messages(
            db,
            workspace.id,
            conversation_id=blackboard.id,
            include_unscoped=True,
        )

        assert [message.id for message in messages] == ["msg-legacy", "msg-blackboard"]


@pytest.mark.asyncio
async def test_normal_conversation_history_excludes_legacy_unscoped_messages():
    async with TestSessionLocal() as db:
        now = datetime.now(timezone.utc)
        user = User(id="user-conv-normal", name="Tester", username="tester-conv-normal")
        workspace = Workspace(
            id="ws-conv-normal",
            name="Workspace",
            description="",
            color="#111111",
            icon="bot",
            created_by=user.id,
        )
        normal = Conversation(
            id="conv-normal-only",
            workspace_id=workspace.id,
            name="Normal",
            is_blackboard_group=False,
            member_node_ids=["agent-1", "agent-2"],
            member_hash="normal-only-hash",
        )
        db.add_all([user, workspace, normal])
        await db.flush()
        db.add_all([
            WorkspaceMessage(
                id="msg-normal-legacy",
                workspace_id=workspace.id,
                sender_type="agent",
                sender_id="agent-1",
                sender_name="Legacy",
                content="legacy hello",
                message_type="chat",
                created_at=now - timedelta(minutes=2),
            ),
            WorkspaceMessage(
                id="msg-normal-only",
                workspace_id=workspace.id,
                sender_type="agent",
                sender_id="agent-2",
                sender_name="Normal",
                content="normal hello",
                message_type="chat",
                conversation_id=normal.id,
                created_at=now - timedelta(minutes=1),
            ),
        ])
        await db.commit()

        messages = await get_recent_messages(db, workspace.id, conversation_id=normal.id)

        assert [message.id for message in messages] == ["msg-normal-only"]


@pytest.mark.asyncio
async def test_record_message_sanitizes_agent_content_and_conversation_preview():
    async with TestSessionLocal() as db:
        user = User(id="user-record-sanitize", name="Tester", username="tester-record-sanitize")
        workspace = Workspace(
            id="ws-record-sanitize",
            name="Workspace",
            description="",
            color="#111111",
            icon="bot",
            created_by=user.id,
        )
        conversation = Conversation(
            id="conv-record-sanitize",
            workspace_id=workspace.id,
            name="Normal",
            is_blackboard_group=False,
            member_node_ids=["agent-1"],
            member_hash="record-sanitize",
        )
        db.add_all([user, workspace, conversation])
        await db.commit()

        message = await record_message(
            db,
            workspace_id=workspace.id,
            sender_type="agent",
            sender_id="agent-1",
            sender_name="Agent",
            content="<think>English reasoning</think>\n中文正文",
            conversation_id=conversation.id,
        )

        await db.refresh(conversation)

        assert message.content == "中文正文"
        assert conversation.last_message_preview == "中文正文"
