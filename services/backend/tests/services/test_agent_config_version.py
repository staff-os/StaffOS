"""智能体配置版本：快照口径、no-op 检测、乐观锁。"""

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError
from app.models.agent_config_version import AgentConfigVersion
from app.models.instance import Instance
from app.models.instance_mcp_server import InstanceMcpServer
from app.models.skill import InstanceSkill, Skill
from app.services import agent_config_version as cv

pytestmark = pytest.mark.asyncio


async def _add_skill(
    db: AsyncSession, instance_id: str, slug: str, *, version: str = "1.0.0",
) -> Skill:
    skill = Skill(name=slug, slug=slug, version=version)
    db.add(skill)
    await db.flush()
    db.add(InstanceSkill(
        instance_id=instance_id, skill_id=skill.id, installed_version=version,
    ))
    await db.commit()
    return skill


async def _version_count(db: AsyncSession, instance_id: str) -> int:
    return int(await db.scalar(
        select(func.count()).select_from(AgentConfigVersion).where(
            AgentConfigVersion.instance_id == instance_id,
            AgentConfigVersion.deleted_at.is_(None),
        )
    ) or 0)


async def test_first_call_creates_v1(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    row = await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    assert row.version == 1
    assert row.snapshot_hash
    assert row.archived_at is None
    assert await _version_count(db_session, test_instance_fixture.id) == 1


async def test_no_op_reuses_the_same_version(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """配置没实质变化就复用现有版本 —— no-op 检测是 hash 比对的副产品。"""
    first = await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    for _ in range(3):
        again = await cv.ensure_current_version(db_session, test_instance_fixture)
        await db_session.commit()
        assert again.id == first.id
        assert again.version == 1

    assert await _version_count(db_session, test_instance_fixture.id) == 1


async def test_installing_a_skill_bumps_the_version(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    await _add_skill(db_session, test_instance_fixture.id, "excel-master")

    row = await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()
    assert row.version == 2
    assert row.snapshot["skills"] == [{"slug": "excel-master", "version": "1.0.0"}]


async def test_identity_change_bumps_the_version(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    test_instance_fixture.agent_description = "改了人设描述"
    await db_session.commit()

    row = await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()
    assert row.version == 2
    assert row.snapshot["identity"]["description"] == "改了人设描述"


async def test_list_order_does_not_count_as_a_change(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """技能/MCP 的行顺序不该被当成配置变化，否则 hash 天天变、版本号天天涨。"""
    await _add_skill(db_session, test_instance_fixture.id, "b-skill")
    await _add_skill(db_session, test_instance_fixture.id, "a-skill")
    first = await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    snap = await cv.build_config_snapshot(db_session, test_instance_fixture)
    assert [s["slug"] for s in snap["skills"]] == ["a-skill", "b-skill"]
    assert cv.snapshot_hash(snap) == first.snapshot_hash


async def test_secrets_never_enter_the_snapshot(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """快照要能给人看、能进审计，不能夹带凭据。"""
    test_instance_fixture.env_vars = '{"OPENAI_API_KEY": "sk-super-secret"}'
    test_instance_fixture.proxy_token = "proxy-super-secret"
    test_instance_fixture.wp_api_key = "staffos-wp-super-secret"
    db_session.add(InstanceMcpServer(
        instance_id=test_instance_fixture.id,
        name="github", transport="stdio", command="npx",
        env={"GITHUB_TOKEN": "ghp-super-secret"},
        headers={"Authorization": "Bearer header-super-secret"},
    ))
    await db_session.commit()

    snapshot = await cv.build_config_snapshot(db_session, test_instance_fixture)
    blob = str(snapshot)
    assert "super-secret" not in blob
    # MCP server 本身还是记下来了，只是不带 env / headers
    assert snapshot["mcp"] == [{
        "name": "github", "transport": "stdio", "command": "npx",
        "url": None, "args": None, "is_active": True,
    }]


async def test_compute_fields_are_not_in_the_snapshot(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """算力归 DeployRecord 那条线管，改副本数不该产生新的配置版本。"""
    first = await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    test_instance_fixture.replicas = 3
    test_instance_fixture.cpu_limit = "4000m"
    test_instance_fixture.storage_size = "200Gi"
    await db_session.commit()

    again = await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()
    assert again.version == first.version


async def test_version_match_passes_when_expected_is_omitted(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """省略 = last-write-wins，给 CI 里的声明式 apply 循环用。"""
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()
    await cv.ensure_version_match(db_session, test_instance_fixture, None)


async def test_version_match_conflicts_on_stale_expectation(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()
    await _add_skill(db_session, test_instance_fixture.id, "later-skill")
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    # 基于 v1 提交，但当前已经是 v2
    with pytest.raises(ConflictError) as exc:
        await cv.ensure_version_match(db_session, test_instance_fixture, 1)
    assert exc.value.status_code == 409
    assert exc.value.message_key == "errors.instance.config_version_conflict"

    # 基于当前版本提交则放行
    await cv.ensure_version_match(db_session, test_instance_fixture, 2)


async def test_version_match_catches_changes_that_have_no_version_row_yet(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """比内容不比版本号 —— 否则惰性 materialize 的路径上「有锁其实没锁」。

    技能装卸这类路径没插桩，改完配置后版本号还是 v1。按版本号比会放行一个真实
    冲突；按快照 hash 比才拦得住。
    """
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    # 配置真的变了，但没人调 ensure_current_version，版本号仍停在 1
    await _add_skill(db_session, test_instance_fixture.id, "sneaky-skill")
    assert await cv.current_version_number(db_session, test_instance_fixture.id) == 1

    with pytest.raises(ConflictError):
        await cv.ensure_version_match(db_session, test_instance_fixture, 1)


async def test_version_match_forgives_a_revert(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """改走又改回来 → 放行。调用方基于的内容和当下的内容确实一致。"""
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    original = test_instance_fixture.agent_description
    test_instance_fixture.agent_description = "临时改一下"
    await db_session.commit()
    await cv.ensure_current_version(db_session, test_instance_fixture)
    await db_session.commit()

    test_instance_fixture.agent_description = original
    await db_session.commit()

    await cv.ensure_version_match(db_session, test_instance_fixture, 1)


async def test_version_match_passes_when_nothing_recorded_yet(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """一条版本都没有时，调用方手里的 expected 不可能是从我们这儿拿的。"""
    await cv.ensure_version_match(db_session, test_instance_fixture, 7)


async def test_safe_variant_swallows_failures(
    db_session: AsyncSession, test_instance_fixture: Instance, monkeypatch,
):
    """版本记不上是个遗憾，但不该把用户真正要做的那件事连累成失败。"""
    async def _boom(*_a, **_kw):
        raise RuntimeError("db exploded")

    monkeypatch.setattr(cv, "build_config_snapshot", _boom)
    assert await cv.ensure_current_version_safe(db_session, test_instance_fixture) is None
