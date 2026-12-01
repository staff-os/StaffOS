"""update_agent 与 node_cards 的同步。

成员展示名变更后，对应的工作区卡片应同步更新。
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.models.cluster import Cluster
from app.models.instance import Instance
from app.models.node_card import NodeCard
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_agent import WorkspaceAgent
from app.schemas.workspace import UpdateAgentRequest
from app.services import workspace_service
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
async def test_update_agent_syncs_node_card_name_on_rename():
    async with TestSessionLocal() as db:
        user = User(id="user-agent-rename", name="Tester", username="tester-agent-rename")
        cluster = Cluster(
            id="cluster-agent-rename",
            name="Cluster",
            created_by=user.id,
        )
        workspace = Workspace(
            id="ws-agent-rename",
            name="Workspace",
            description="",
            color="#111111",
            icon="bot",
            created_by=user.id,
        )
        instance = Instance(
            id="inst-agent-rename",
            name="Agent Origin",
            slug="agent-rename",
            cluster_id=cluster.id,
            namespace="default",
            image_version="latest",
            created_by=user.id,
            workspace_id=workspace.id,
            status="running",
        )
        agent = WorkspaceAgent(
            id="wa-agent-rename",
            workspace_id=workspace.id,
            instance_id=instance.id,
            display_name="Agent Origin",
        )
        card = NodeCard(
            id="card-agent-rename",
            node_type="agent",
            node_id=instance.id,
            workspace_id=workspace.id,
            hex_q=1,
            hex_r=0,
            name="Agent Origin",
        )
        db.add_all([user, cluster, workspace, instance, agent, card])
        await db.commit()

        updated = await workspace_service.update_agent(
            db,
            workspace.id,
            instance.id,
            UpdateAgentRequest(display_name="Agent Renamed"),
        )

        await db.refresh(card)
        assert updated is not None
        assert updated.display_name == "Agent Renamed"
        assert card.name == "Agent Renamed"
        # 卡片位置不再随员工改动，改名不能把它挪走
        assert (card.hex_q, card.hex_r) == (1, 0)
