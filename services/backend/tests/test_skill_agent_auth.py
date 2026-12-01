"""AI 员工自带 token 调技能接口时的鉴权口径。

单租户下没有组织维度，这里保留的不变量只剩两条：agent actor 免成员校验直达
服务层；以及它只能操作自己的实例，跨实例一律 403。
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.api import skills
from app.core.security import AuthActor, _auth_actor
from app.schemas.skill import InstallSkillRequest, UninstallSkillRequest


@pytest.fixture
def agent_actor():
    token = _auth_actor.set(AuthActor("agent", "inst-1", "Hermes"))
    try:
        yield
    finally:
        _auth_actor.reset(token)


async def test_agent_instance_skill_records_skips_member_check(monkeypatch, agent_actor):
    db = object()
    get_instance_skill_records = AsyncMock(return_value=[])
    monkeypatch.setattr(skills.skill_service, "get_instance_skill_records", get_instance_skill_records)

    response = await skills.instance_skill_records("inst-1", db=db, current_user=None)

    assert response.data == []
    get_instance_skill_records.assert_awaited_once_with(db, "inst-1")


async def test_agent_instance_skills_skips_member_check(monkeypatch, agent_actor):
    db = object()
    get_instance_skills = AsyncMock(return_value=[])
    monkeypatch.setattr(skills.skill_service, "get_instance_skills", get_instance_skills)

    response = await skills.instance_skills("inst-1", db=db, current_user=None)

    assert response.data == []
    get_instance_skills.assert_awaited_once_with(db, "inst-1")


async def test_agent_install_skill_skips_member_check(monkeypatch, agent_actor):
    db = object()
    install_skill = AsyncMock(return_value={"status": "installed"})
    monkeypatch.setattr(skills.skill_service, "install_skill", install_skill)

    response = await skills.install_skill(
        "inst-1",
        InstallSkillRequest(skill_slug="staffos-skill-discovery"),
        db=db,
        current_user=None,
    )

    assert response.data == {"status": "installed"}
    install_skill.assert_awaited_once_with(db, "inst-1", "staffos-skill-discovery")


async def test_agent_uninstall_skill_skips_member_check(monkeypatch, agent_actor):
    db = object()
    uninstall_skill = AsyncMock(return_value={"status": "uninstalled"})
    monkeypatch.setattr(skills.skill_service, "uninstall_skill", uninstall_skill)

    response = await skills.uninstall_skill(
        "inst-1",
        UninstallSkillRequest(skill_id="skill-1"),
        db=db,
        current_user=None,
    )

    assert response.data == {"status": "uninstalled"}
    uninstall_skill.assert_awaited_once_with(db, "inst-1", "skill-1")


async def test_agent_skill_route_rejects_other_instance(monkeypatch, agent_actor):
    db = object()
    install_skill = AsyncMock()
    monkeypatch.setattr(skills.skill_service, "install_skill", install_skill)

    with pytest.raises(HTTPException) as exc:
        await skills.install_skill(
            "inst-2",
            InstallSkillRequest(skill_slug="staffos-skill-discovery"),
            db=db,
            current_user=None,
        )

    assert exc.value.status_code == 403
    assert exc.value.detail["message_key"] == "errors.instance.agent_access_forbidden"
    install_skill.assert_not_awaited()
