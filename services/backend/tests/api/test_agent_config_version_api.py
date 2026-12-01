"""配置版本的接口层：会话钉版本、漂移提示、乐观锁、归档。"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.instance import Instance
from app.models.skill import InstanceSkill, Skill
from app.models.user import User
from app.models.workbench_session import WorkbenchSession
from app.models.workspace import Workspace
from app.services import agent_config_version as cv, workbench_service

pytestmark = pytest.mark.asyncio

_VERSIONS_URL = "/api/v1/instances/{iid}/config-versions"


async def _install_skill(db: AsyncSession, instance_id: str, slug: str) -> None:
    skill = Skill(name=slug, slug=slug, version="1.0.0")
    db.add(skill)
    await db.flush()
    db.add(InstanceSkill(
        instance_id=instance_id, skill_id=skill.id, installed_version="1.0.0",
    ))
    await db.commit()


async def test_new_session_pins_the_current_version(
    db_session: AsyncSession,
    test_user_fixture: User,
    test_workspace_fixture: Workspace,
    test_instance_fixture: Instance,
):
    session = await workbench_service.create_workbench_session(
        db_session, test_workspace_fixture.id, test_user_fixture.id,
        title="s", instance_id=test_instance_fixture.id,
    )
    assert session.agent_config_version == 1


async def test_dispatch_session_pins_nothing(
    db_session: AsyncSession,
    test_user_fixture: User,
    test_workspace_fixture: Workspace,
):
    """任务会话不绑实例，没有「哪个员工的配置」可钉。"""
    session = await workbench_service.create_workbench_session(
        db_session, test_workspace_fixture.id, test_user_fixture.id,
        title="任务", kind="dispatch",
    )
    assert session.agent_config_version is None


async def test_session_reports_drift_after_the_config_changes(
    portal_client,
    db_session: AsyncSession,
    test_user_fixture: User,
    test_workspace_fixture: Workspace,
    test_instance_fixture: Instance,
):
    """会话钉住的版本不变，但当前版本前进了 —— 这正是「配置漂移」要显形的地方。"""
    session = await workbench_service.create_workbench_session(
        db_session, test_workspace_fixture.id, test_user_fixture.id,
        title="s", instance_id=test_instance_fixture.id,
    )

    resp = await portal_client.get(f"/api/v1/workbench/sessions/{session.id}")
    data = resp.json()["data"]
    assert data["agent_config_version"] == 1
    assert data["agent_config_current_version"] == 1
    assert data["agent_config_drifted"] is False

    await _install_skill(db_session, test_instance_fixture.id, "new-skill")
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    resp = await portal_client.get(f"/api/v1/workbench/sessions/{session.id}")
    data = resp.json()["data"]
    # 钉住的那个不动 —— 归因记录不该被后来的改动改写
    assert data["agent_config_version"] == 1
    assert data["agent_config_current_version"] == 2
    assert data["agent_config_drifted"] is True


async def test_version_list_and_snapshot(
    portal_client, db_session: AsyncSession, test_instance_fixture: Instance,
):
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    resp = await portal_client.get(_VERSIONS_URL.format(iid=test_instance_fixture.id))
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["current_version"] == 1
    assert [v["version"] for v in data["versions"]] == [1]
    # 列表里不带快照正文
    assert data["versions"][0]["snapshot"] is None
    # 覆盖范围随响应返回，免得看的人当成全量配置
    assert "persona_files" in data["covers"]["excluded"]
    assert "skills" in data["covers"]["included"]

    resp = await portal_client.get(
        f"{_VERSIONS_URL.format(iid=test_instance_fixture.id)}/1",
    )
    snapshot = resp.json()["data"]["snapshot"]
    assert snapshot is not None
    assert "identity" in snapshot and "skills" in snapshot


async def test_stale_expected_version_is_rejected(
    portal_client, db_session: AsyncSession, test_instance_fixture: Instance,
):
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()
    await _install_skill(db_session, test_instance_fixture.id, "s1")
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    resp = await portal_client.patch(
        f"/api/v1/instances/{test_instance_fixture.id}/agent-profile",
        json={"description": "基于旧版本改的", "expected_config_version": 1},
    )
    assert resp.status_code == 409
    assert resp.json()["message_key"] == "errors.instance.config_version_conflict"

    # 省略则 last-write-wins
    resp = await portal_client.patch(
        f"/api/v1/instances/{test_instance_fixture.id}/agent-profile",
        json={"description": "不带版本就直接写"},
    )
    assert resp.status_code == 200, resp.text


async def test_config_endpoint_advances_the_version(
    portal_client, db_session: AsyncSession, test_instance_fixture: Instance,
):
    """改完配置顺手推进版本号，界面上不用等到下次开会话才看见。"""
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    resp = await portal_client.patch(
        f"/api/v1/instances/{test_instance_fixture.id}/auto-dispatch",
        json={"enabled": True},
    )
    assert resp.status_code == 200, resp.text
    assert await cv.current_version_number(db_session, test_instance_fixture.id) == 2


async def test_archive_hides_from_the_default_list_but_keeps_the_row(
    portal_client, db_session: AsyncSession, test_instance_fixture: Instance,
):
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()
    await _install_skill(db_session, test_instance_fixture.id, "s1")
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    url = _VERSIONS_URL.format(iid=test_instance_fixture.id)
    assert (await portal_client.post(f"{url}/1/archive")).status_code == 200

    data = (await portal_client.get(url)).json()["data"]
    assert [v["version"] for v in data["versions"]] == [2]

    data = (await portal_client.get(f"{url}?include_archived=true")).json()["data"]
    assert [v["version"] for v in data["versions"]] == [2, 1]

    # 单条仍查得到：已经钉了这个版本的会话不能变成查无此项
    resp = await portal_client.get(f"{url}/1")
    assert resp.status_code == 200
    assert resp.json()["data"]["archived"] is True


async def test_current_version_cannot_be_archived(
    portal_client, db_session: AsyncSession, test_instance_fixture: Instance,
):
    """当前版本就是这个员工此刻的样子，藏起来只会让人看不懂现状。"""
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    url = _VERSIONS_URL.format(iid=test_instance_fixture.id)
    resp = await portal_client.post(f"{url}/1/archive")
    assert resp.status_code == 400
    assert resp.json()["message_key"] == "errors.instance.config_version_is_current"


async def test_legacy_session_without_a_pin_never_reports_drift(
    portal_client,
    db_session: AsyncSession,
    test_user_fixture: User,
    test_workspace_fixture: Workspace,
    test_instance_fixture: Instance,
):
    """迁移前的存量会话没有归因记录，按「不知道」处理，不能假装有。"""
    session = WorkbenchSession(
        workspace_id=test_workspace_fixture.id,
        user_id=test_user_fixture.id,
        instance_id=test_instance_fixture.id,
        title="存量会话",
        status="active",
    )
    db_session.add(session)
    await db_session.commit()
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    data = (await portal_client.get(
        f"/api/v1/workbench/sessions/{session.id}",
    )).json()["data"]
    assert data["agent_config_version"] is None
    assert data["agent_config_drifted"] is False
