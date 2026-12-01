"""Tests for Fix A: caching external-registry skills locally before install.

The market browse path queries the aggregator (local + remote), but the install
path historically only looked at the local ``skills`` table — so remote skills
could be browsed yet never installed. ``hydrate_skill_from_registry`` bridges this.
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.models.skill import Skill, SkillReviewStatus
from app.services import skill_service
from app.services.registry_adapter import RegistrySkillDetail
from tests.conftest import TEST_DATABASE_URL  # 受 TEST_DATABASE_URL 环境变量覆盖

engine = create_async_engine(TEST_DATABASE_URL, echo=False)
TestSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture
async def require_test_db():
    try:
        async with engine.connect():
            yield
    except Exception:
        pytest.skip("PostgreSQL test database is not available")


class _FakeAggregator:
    def __init__(self, detail: RegistrySkillDetail | None):
        self._detail = detail

    async def get_skill(self, slug: str):
        return self._detail


def _remote_detail(slug: str = "remote-skill") -> RegistrySkillDetail:
    return RegistrySkillDetail(
        slug=slug,
        name="Remote Skill",
        description="A skill that only lives on a remote registry",
        short_description="remote",
        version="2.1.0",
        tags=["remote", "demo"],
        category="skill",
        source="official",
        manifest={"skill": {"name": slug, "content": "remote content"}},
        review_status="approved",
        is_published=True,
        source_registry="remote",
        source_registry_name="Remote",
    )


@pytest.mark.asyncio
async def test_hydrate_caches_remote_skill_locally(require_test_db, monkeypatch):
    monkeypatch.setattr(
        skill_service, "get_aggregator", lambda: _FakeAggregator(_remote_detail())
    )
    async with TestSessionLocal() as db:
        skill = await skill_service.hydrate_skill_from_registry(db, "remote-skill")

        assert skill is not None
        assert skill.slug == "remote-skill"
        assert skill.version == "2.1.0"
        assert skill.source_registry == "remote"
        assert skill.review_status == SkillReviewStatus.approved
        assert skill.is_published is True
        assert skill.synced_at is not None

        # Persisted and resolvable by the normal local lookup the installer uses.
        local = await skill_service.get_skill_by_slug(db, "remote-skill")
        assert local is not None and local.id == skill.id

        await db.delete(await db.get(Skill, skill.id))
        await db.commit()


@pytest.mark.asyncio
async def test_hydrate_returns_none_for_local_only_skill(require_test_db, monkeypatch):
    """A skill resolved from the local registry must not be re-cached."""
    detail = _remote_detail()
    detail.source_registry = "local"
    monkeypatch.setattr(skill_service, "get_aggregator", lambda: _FakeAggregator(detail))
    async with TestSessionLocal() as db:
        assert await skill_service.hydrate_skill_from_registry(db, "remote-skill") is None


@pytest.mark.asyncio
async def test_hydrate_returns_none_when_unresolved(require_test_db, monkeypatch):
    monkeypatch.setattr(skill_service, "get_aggregator", lambda: _FakeAggregator(None))
    async with TestSessionLocal() as db:
        assert await skill_service.hydrate_skill_from_registry(db, "nope") is None
