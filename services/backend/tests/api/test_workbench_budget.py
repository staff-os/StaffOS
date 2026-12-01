"""会话 token 预算的门禁与读写接口。

覆盖三件事：超限时哪些入口被拦、哪些仍放行（结算类），以及改/移除预算的三条约束。
"""

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_run import AgentRun
from app.models.workbench_session import WorkbenchSession
from app.models.workspace_message import WorkspaceMessage

pytestmark = pytest.mark.asyncio

_BUDGET_URL = "/api/v1/workbench/sessions/{sid}/budget"
_CHAT_URL = "/api/v1/workbench/sessions/{sid}/chat"


async def _burn(db: AsyncSession, session: WorkbenchSession, tokens: int) -> None:
    db.add(AgentRun(
        session_id=session.id,
        user_id=session.user_id,
        instance_id=session.instance_id,
        goal="t",
        status="completed",
        usage_input_tokens=tokens,
        usage_output_tokens=0,
    ))
    await db.commit()


async def _set_budget(db: AsyncSession, session: WorkbenchSession, limit: int) -> None:
    session.budget_tokens = limit
    await db.commit()


async def test_chat_is_blocked_and_message_is_not_recorded(
    portal_client, db_session, workbench_session_fixture, mock_tunnel_chat_stream,
):
    """超预算返 409，且**不落用户消息**。

    与实例离线时「你的输入已保留」相反：那是暂时性故障、会自己好；超预算不会，
    把消息留在会话里只会让人以为系统会自动重发。
    """
    mock_tunnel_chat_stream([{"content": "hi"}])
    await _set_budget(db_session, workbench_session_fixture, 100)
    await _burn(db_session, workbench_session_fixture, 100)

    before = await db_session.scalar(
        select(func.count()).select_from(WorkspaceMessage).where(
            WorkspaceMessage.workspace_id == workbench_session_fixture.workspace_id,
        )
    )
    resp = await portal_client.post(
        _CHAT_URL.format(sid=workbench_session_fixture.id), json={"message": "hi"},
    )
    assert resp.status_code == 409
    assert resp.json()["message_key"] == "errors.workbench.budget_exhausted.session"

    after = await db_session.scalar(
        select(func.count()).select_from(WorkspaceMessage).where(
            WorkspaceMessage.workspace_id == workbench_session_fixture.workspace_id,
        )
    )
    assert after == before


async def test_raising_the_budget_unblocks_chat(
    portal_client, db_session, workbench_session_fixture, mock_tunnel_chat_stream,
):
    """调高预算即恢复，不需要另外「解除暂停」。"""
    mock_tunnel_chat_stream([{"content": "hi"}])
    await _set_budget(db_session, workbench_session_fixture, 100)
    await _burn(db_session, workbench_session_fixture, 100)

    assert (await portal_client.post(
        _CHAT_URL.format(sid=workbench_session_fixture.id), json={"message": "hi"},
    )).status_code == 409

    resp = await portal_client.put(
        _BUDGET_URL.format(sid=workbench_session_fixture.id),
        json={"budget_tokens": 500},
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["budget_exhausted"] is False

    assert (await portal_client.post(
        _CHAT_URL.format(sid=workbench_session_fixture.id), json={"message": "hi"},
    )).status_code == 200


async def test_settlement_actions_still_pass_when_exhausted(
    portal_client, db_session, workbench_session_fixture, agent_run_fixture,
):
    """结算类动作即便预算已尽也要放行 —— 否则挂着待批准的 run 没人能收尾。

    对位 Managed Agents 的白名单，以及「requires_action 优先级高于 budget_reached」。
    """
    await _set_budget(db_session, workbench_session_fixture, 100)
    await _burn(db_session, workbench_session_fixture, 100)

    # 中断：预算用尽也必须能把跑着的 run 停掉
    resp = await portal_client.post(
        f"/api/v1/workbench/runs/{agent_run_fixture.id}/abort",
    )
    assert resp.status_code != 409


async def test_session_response_carries_budget_fields(
    portal_client, db_session, workbench_session_fixture,
):
    await _set_budget(db_session, workbench_session_fixture, 500)
    await _burn(db_session, workbench_session_fixture, 120)

    resp = await portal_client.get(
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}",
    )
    data = resp.json()["data"]
    assert data["budget_tokens"] == 500
    assert data["budget_tokens_used"] == 120
    assert data["budget_exhausted"] is False
    assert data["budget_removed"] is False


async def test_cannot_attach_a_budget_after_creation(
    portal_client, workbench_session_fixture,
):
    """预算只能在创建时挂。跑了一半才挂上去，前面花掉的部分不在任何人的预期里。"""
    resp = await portal_client.put(
        _BUDGET_URL.format(sid=workbench_session_fixture.id),
        json={"budget_tokens": 1000},
    )
    assert resp.status_code == 400
    assert resp.json()["message_key"] == "errors.workbench.budget_cannot_attach_later"


async def test_new_limit_must_exceed_used(
    portal_client, db_session, workbench_session_fixture,
):
    """等于或小于已用量的上限设完立刻又满，用户以为设好了，下一句话就被拦住。"""
    await _set_budget(db_session, workbench_session_fixture, 500)
    await _burn(db_session, workbench_session_fixture, 300)

    resp = await portal_client.put(
        _BUDGET_URL.format(sid=workbench_session_fixture.id),
        json={"budget_tokens": 300},
    )
    assert resp.status_code == 400
    assert resp.json()["message_key"] == "errors.workbench.budget_below_used"


async def test_removal_is_one_way(
    portal_client, db_session, workbench_session_fixture,
):
    """移除单向，防的是「快超了就先摘掉预算」这条绕过路径。"""
    await _set_budget(db_session, workbench_session_fixture, 500)

    resp = await portal_client.put(
        _BUDGET_URL.format(sid=workbench_session_fixture.id),
        json={"budget_tokens": None},
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["budget_tokens"] is None
    assert resp.json()["data"]["budget_removed"] is True

    resp = await portal_client.put(
        _BUDGET_URL.format(sid=workbench_session_fixture.id),
        json={"budget_tokens": 1000},
    )
    assert resp.status_code == 400
    assert resp.json()["message_key"] == "errors.workbench.budget_removed_is_final"


async def test_budget_can_be_attached_at_creation(
    portal_client, db_session, test_workspace_fixture, test_cluster_fixture,
):
    resp = await portal_client.post(
        "/api/v1/workbench/sessions", json={"title": "带预算", "budget_tokens": 12345},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["budget_tokens"] == 12345
    assert data["budget_tokens_used"] == 0

    row = await db_session.get(WorkbenchSession, data["id"])
    assert row is not None
    assert row.budget_tokens == 12345
