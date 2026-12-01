"""Local database adapter — queries PostgreSQL skills table directly.

Core adapter for pure local mode: when no external registries are configured,
this is the only adapter in the aggregator and provides full functionality
with zero network dependency.
"""

from __future__ import annotations

import json
import logging

from sqlalchemy import exists, func, not_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.models.base import not_deleted
from app.models.skill import Skill
from app.services.registry_adapter import (
    RegistryAdapter,
    RegistrySearchResult,
    RegistrySkillDetail,
    RegistrySkillItem,
)

logger = logging.getLogger(__name__)


def _json_loads(raw: str | None) -> list | dict | None:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None


def _gene_to_item(skill: Skill) -> RegistrySkillItem:
    return RegistrySkillItem(
        slug=skill.slug,
        name=skill.name,
        description=skill.description,
        short_description=skill.short_description,
        version=skill.version,
        tags=_json_loads(skill.tags) or [],
        category=skill.category,
        source=skill.source,
        source_ref=skill.source_ref,
        icon=skill.icon,
        install_count=skill.install_count,
        avg_rating=skill.avg_rating,
        effectiveness_score=skill.effectiveness_score,
        is_featured=skill.is_featured,
        review_status=skill.review_status,
        is_published=skill.is_published,
        manifest=_json_loads(skill.manifest),
        dependencies=_json_loads(skill.dependencies) or [],
        synergies=_json_loads(skill.synergies) or [],
        parent_skill_id=skill.parent_skill_id,
        created_by_instance_id=skill.created_by_instance_id,
        created_by=skill.created_by,
        visibility=getattr(skill, "visibility", "public"),
        created_at=skill.created_at,
        updated_at=skill.updated_at,
        source_registry="local",
        source_registry_name="本地",
        local_id=skill.id,
    )


class LocalAdapter(RegistryAdapter):
    """Adapter that queries the local PostgreSQL ``skills`` table."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        super().__init__(
            registry_id="local",
            registry_name="本地",
            base_url=None,
        )
        self._session_factory = session_factory

    async def search_skills(
        self,
        *,
        keyword: str | None = None,
        tag: str | None = None,
        category: str | None = None,
        source: str | None = None,
        visibility: str | None = None,
        sort: str = "popularity",
        page: int = 1,
        page_size: int = 20,
    ) -> RegistrySearchResult | None:
        async with self._session_factory() as db:
            # Filter to latest *approved* version per slug
            SkillNewer = aliased(Skill)  # noqa: N806 — ORM 别名类沿用类名大小写
            latest_version_filter = not_(
                exists(
                    select(1)
                    .select_from(SkillNewer)
                    .where(
SkillNewer.slug == Skill.slug,
not_deleted(SkillNewer),
SkillNewer.is_published.is_(True),
SkillNewer.review_status == "approved",
SkillNewer.created_at > Skill.created_at,
                    )
                )
            )

            # Only show skills that are published AND approved by admin
            base = select(Skill).where(
                not_deleted(Skill),
                Skill.is_published.is_(True),
                Skill.review_status == "approved",
                latest_version_filter,
            )

            if visibility in ("org_private", "public"):
                base = base.where(Skill.visibility == visibility)

            if keyword:
                base = base.where(
                    Skill.name.ilike(f"%{keyword}%") | Skill.slug.ilike(f"%{keyword}%")
                )
            if tag:
                base = base.where(Skill.tags.ilike(f'%"{tag}"%'))
            if category:
                base = base.where(Skill.category == category)
            if source:
                base = base.where(Skill.source == source)

            count_q = select(func.count()).select_from(base.subquery())
            total = (await db.execute(count_q)).scalar() or 0

            sort_map = {
                "popularity": Skill.install_count.desc(),
                "rating": Skill.avg_rating.desc(),
                "effectiveness": Skill.effectiveness_score.desc(),
                "newest": Skill.created_at.desc(),
            }
            base = base.order_by(sort_map.get(sort, Skill.install_count.desc()))
            base = base.offset((page - 1) * page_size).limit(page_size)

            result = await db.execute(base)
            skills = result.scalars().all()
            items = [_gene_to_item(g) for g in skills]
            return RegistrySearchResult(items=items, total=total)

    async def get_skill(self, slug: str) -> RegistrySkillDetail | None:
        async with self._session_factory() as db:
            stmt = (
                select(Skill)
                .where(
                    not_deleted(Skill),
                    Skill.slug == slug,
                    Skill.is_published.is_(True),
                    Skill.review_status == "approved",
                )
                .order_by(Skill.created_at.desc())
                .limit(1)
            )
            result = await db.execute(stmt)
            skill = result.scalar_one_or_none()
            if not skill:
                stmt = (
                    select(Skill)
                    .where(not_deleted(Skill), Skill.slug == slug)
                    .order_by(Skill.created_at.desc())
                    .limit(1)
                )
                result = await db.execute(stmt)
                skill = result.scalar_one_or_none()
            if not skill:
                return None
            item = _gene_to_item(skill)
            return RegistrySkillDetail(**item.model_dump())

    async def get_manifest(self, slug: str, version: str | None = None) -> dict | None:
        async with self._session_factory() as db:
            stmt = select(Skill.manifest).where(not_deleted(Skill), Skill.slug == slug)
            if version:
                stmt = stmt.where(Skill.version == version)
            else:
                stmt = stmt.order_by(Skill.created_at.desc()).limit(1)
            result = await db.execute(stmt)
            raw = result.scalar_one_or_none()
            return _json_loads(raw) if raw else None

    async def get_featured(self, limit: int = 10) -> list[RegistrySkillItem] | None:
        async with self._session_factory() as db:
            stmt = (
                select(Skill)
                .where(
                    not_deleted(Skill),
                    Skill.is_published.is_(True),
                    Skill.review_status == "approved",
                )
                .order_by(Skill.install_count.desc())
                .limit(limit)
            )
            result = await db.execute(stmt)
            skills = result.scalars().all()
            return [_gene_to_item(g) for g in skills]

    async def get_tags(self) -> list[dict] | None:
        async with self._session_factory() as db:
            stmt = select(Skill.tags).where(
                not_deleted(Skill),
                Skill.is_published.is_(True),
                Skill.review_status == "approved",
                Skill.tags.isnot(None),
            )
            result = await db.execute(stmt)
            all_tags: dict[str, int] = {}
            for (raw_tags,) in result.all():
                parsed = _json_loads(raw_tags)
                if isinstance(parsed, list):
                    for t in parsed:
                        if isinstance(t, str) and t:
                            all_tags[t] = all_tags.get(t, 0) + 1
            return [{"tag": k, "count": v} for k, v in sorted(all_tags.items(), key=lambda x: -x[1])]

    async def get_synergies(self, slug: str) -> list[dict] | None:
        async with self._session_factory() as db:
            stmt = (
                select(Skill.synergies)
                .where(not_deleted(Skill), Skill.slug == slug)
                .order_by(Skill.created_at.desc())
                .limit(1)
            )
            result = await db.execute(stmt)
            raw = result.scalar_one_or_none()
            parsed = _json_loads(raw) if raw else None
            return parsed if isinstance(parsed, list) else None

    async def publish_skill(self, manifest: dict) -> dict | None:
        return None

    async def report_install(self, slug: str) -> bool:
        async with self._session_factory() as db:
            stmt = (
                select(Skill)
                .where(not_deleted(Skill), Skill.slug == slug)
                .order_by(Skill.created_at.desc())
                .limit(1)
            )
            result = await db.execute(stmt)
            skill = result.scalar_one_or_none()
            if skill:
                skill.install_count = (skill.install_count or 0) + 1
                await db.commit()
                return True
            return False

    async def report_effectiveness(
        self, slug: str, metric_type: str, value: float
    ) -> bool:
        return False
