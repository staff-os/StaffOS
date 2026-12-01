"""会话列表上的「还在跑」标记。

前端原本只认本端的流式状态，刷新一下就什么都不知道了 —— 正在跑的任务和跑完的任务
在列表里长得一模一样。这一位按库里 run 的状态算，跟谁在看无关。
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_run import AgentRun
from app.models.user import User
from app.models.workbench_session import WorkbenchSession
from app.models.workspace import Workspace
from app.services import workbench_service

pytestmark = pytest.mark.asyncio

API = "/api/v1"


async def _mk_run(
    db: AsyncSession,
    session: WorkbenchSession,
    status: str,
    started_at: datetime | None = None,
) -> AgentRun:
    run = AgentRun(
        session_id=session.id,
        user_id=session.user_id,
        instance_id=session.instance_id,
        goal="t",
        status=status,
    )
    if started_at is not None:
        run.started_at = started_at
    db.add(run)
    await db.commit()
    await db.refresh(run)
    return run


async def _listed(client, session_id: str) -> dict:
    resp = await client.get(f"{API}/workbench/sessions")
    assert resp.status_code == 200, resp.text
    rows = [s for s in resp.json()["data"]["sessions"] if s["id"] == session_id]
    assert rows, "会话不在列表里"
    return rows[0]


async def test_no_run_is_not_running(
    portal_client, workbench_session_fixture: WorkbenchSession,
):
    assert (await _listed(portal_client, workbench_session_fixture.id))["running"] is False


@pytest.mark.parametrize("status", ["pending", "planning", "running", "paused"])
async def test_unfinished_run_marks_the_session_running(
    portal_client, db_session: AsyncSession,
    workbench_session_fixture: WorkbenchSession, status: str,
):
    """paused 是停在审批门上等人点头，对用户来说同样是「这事还没完」。"""
    await _mk_run(db_session, workbench_session_fixture, status)
    assert (await _listed(portal_client, workbench_session_fixture.id))["running"] is True


@pytest.mark.parametrize("status", ["completed", "failed", "aborted"])
async def test_finished_run_leaves_the_session_idle(
    portal_client, db_session: AsyncSession,
    workbench_session_fixture: WorkbenchSession, status: str,
):
    await _mk_run(db_session, workbench_session_fixture, status)
    assert (await _listed(portal_client, workbench_session_fixture.id))["running"] is False


async def test_ancient_running_run_is_treated_as_dead(
    portal_client, db_session: AsyncSession,
    workbench_session_fixture: WorkbenchSession,
):
    """引擎崩在半路会留下永远 running 的行。不设时效的话，那条会话就永远挂着「执行中」。"""
    await _mk_run(
        db_session, workbench_session_fixture, "running",
        started_at=datetime.now(timezone.utc) - timedelta(hours=7),
    )
    assert (await _listed(portal_client, workbench_session_fixture.id))["running"] is False


async def test_running_is_per_session(
    portal_client, db_session: AsyncSession,
    test_user_fixture: User, test_workspace_fixture: Workspace,
    workbench_session_fixture: WorkbenchSession,
):
    """一条会话在跑，不该把同一个人的其他会话也点亮。"""
    other = await workbench_service.create_workbench_session(
        db_session, test_workspace_fixture.id, test_user_fixture.id, title="闲着的",
    )
    await _mk_run(db_session, workbench_session_fixture, "running")

    assert (await _listed(portal_client, workbench_session_fixture.id))["running"] is True
    assert (await _listed(portal_client, other.id))["running"] is False


async def test_single_session_endpoint_reports_it_too(
    portal_client, db_session: AsyncSession,
    workbench_session_fixture: WorkbenchSession,
):
    """详情接口没有批量预算那一步，走的是现查那条分支。"""
    await _mk_run(db_session, workbench_session_fixture, "running")
    resp = await portal_client.get(
        f"{API}/workbench/sessions/{workbench_session_fixture.id}",
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["running"] is True
