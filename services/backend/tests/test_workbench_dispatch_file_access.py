"""任务会话（kind=dispatch）读沙箱文件时的实例解析与越权拦截。

任务会话不绑实例，产物 URL 自带 ``instance_id``（见 ``session_artifacts``），
所以这个参数是用户可改的输入。``_resolve_session_instance`` 必须回查本会话的
run 树，否则就成了「随便填个实例 id 就能读它沙箱」的口子。
"""

from uuid import uuid4

import pytest

from app.api.portal import workbench
from app.core.exceptions import BadRequestError, ForbiddenError
from app.models.agent_run import AgentRun
from app.models.cluster import Cluster
from app.models.instance import Instance
from app.models.user import User
from app.models.workbench_session import SessionKind, WorkbenchSession
from app.models.workspace import Workspace
from tests.conftest import TestSessionLocal


@pytest.fixture
async def dispatch_data():
    """一位用户 + 两个实例：delegated 在任务会话里被委派过，outsider 没有。

    另建一条绑定 delegated 的单聊会话，用于验证单聊分支忽略 instance_id。
    """
    suffix = uuid4().hex[:8]
    user = User(
        id=f"user-dsp-{suffix}",
        name="Dispatch User",
        email=f"dispatch-{suffix}@example.com",
        username=f"dispatch-{suffix}",
        password_hash="x",
    )
    workspace = Workspace(
        id=f"ws-dsp-{suffix}", name="Dispatch WS", created_by=user.id,
    )
    cluster = Cluster(
        id=f"cluster-dsp-{suffix}",
        name=f"Cluster {suffix}",
        compute_provider="docker",
        created_by=user.id,
    )

    def _instance(tag: str) -> Instance:
        return Instance(
            id=f"inst-dsp-{tag}-{suffix}",
            name=f"{tag}-agent-{suffix}",
            slug=f"{tag}-agent-{suffix}",
            cluster_id=cluster.id,
            namespace="test-ns",
            image_version="v1",
            created_by=user.id,
        )

    delegated = _instance("delegated")
    outsider = _instance("outsider")

    dispatch_session = WorkbenchSession(
        id=f"sess-dsp-{suffix}",
        workspace_id=workspace.id,
        user_id=user.id,
        instance_id=None,
        title="任务会话",
        kind=SessionKind.dispatch,
    )
    agent_session = WorkbenchSession(
        id=f"sess-chat-{suffix}",
        workspace_id=workspace.id,
        user_id=user.id,
        instance_id=delegated.id,
        title="单聊会话",
        kind=SessionKind.agent,
    )
    # 编排器每次委派都会给被委派者建一条子 run，这条记录即「参与过本会话」的凭据。
    child_run = AgentRun(
        id=f"run-dsp-{suffix}",
        session_id=dispatch_session.id,
        user_id=user.id,
        instance_id=delegated.id,
        goal="做个 pdf",
        status="succeeded",
    )

    try:
        async with TestSessionLocal() as db:
            # 模型间存在外键环（如 instances ↔ workspaces），一次 add_all 会被
            # SQLAlchemy 任意断环导致 FK 冲突，故按依赖顺序分批 flush。
            for batch in (
                [user], [workspace, cluster],
                [delegated, outsider], [dispatch_session, agent_session],
                [child_run],
            ):
                db.add_all(batch)
                await db.flush()
            await db.commit()
    except Exception as exc:
        pytest.skip(f"test database unavailable: {exc}")

    return {
        "user": user,
        "dispatch_session_id": dispatch_session.id,
        "agent_session_id": agent_session.id,
        "delegated_id": delegated.id,
        "outsider_id": outsider.id,
    }


@pytest.mark.asyncio
async def test_dispatch_session_requires_instance_id(dispatch_data):
    async with TestSessionLocal() as db:
        with pytest.raises(BadRequestError):
            await workbench._resolve_session_instance(
                db, dispatch_data["user"], dispatch_data["dispatch_session_id"],
            )


@pytest.mark.asyncio
async def test_dispatch_session_rejects_undelegated_instance(dispatch_data):
    """没在本会话干过活的实例，即使同组织同属主也不能读它的沙箱。"""
    async with TestSessionLocal() as db:
        with pytest.raises(ForbiddenError):
            await workbench._resolve_session_instance(
                db, dispatch_data["user"], dispatch_data["dispatch_session_id"],
                dispatch_data["outsider_id"],
            )


@pytest.mark.asyncio
async def test_dispatch_session_accepts_delegated_instance(dispatch_data):
    async with TestSessionLocal() as db:
        inst = await workbench._resolve_session_instance(
            db, dispatch_data["user"], dispatch_data["dispatch_session_id"],
            dispatch_data["delegated_id"],
        )
    assert inst.id == dispatch_data["delegated_id"]


@pytest.mark.asyncio
async def test_agent_session_ignores_instance_id(dispatch_data):
    """单聊行为不变：instance_id 被忽略，永远解析到会话绑定的那位员工。"""
    async with TestSessionLocal() as db:
        inst = await workbench._resolve_session_instance(
            db, dispatch_data["user"], dispatch_data["agent_session_id"],
            dispatch_data["outsider_id"],
        )
    assert inst.id == dispatch_data["delegated_id"]
