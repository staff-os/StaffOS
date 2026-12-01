"""Instance template CRUD service."""

import json
import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.models.base import not_deleted
from app.models.instance import Instance
from app.models.instance_template import InstanceTemplate, TemplateItem
from app.models.skill import InstanceSkill, Skill
from app.schemas.instance_template import (
    InstanceTemplateCreate,
    InstanceTemplateFromInstance,
    InstanceTemplateInfo,
    InstanceTemplateUpdate,
    SkillRef,
    TemplateItemInput,
    TemplateItemRef,
)

logger = logging.getLogger(__name__)


async def _get_template_model(db: AsyncSession, template_id: str) -> InstanceTemplate:
    result = await db.execute(
        select(InstanceTemplate).where(InstanceTemplate.id == template_id, not_deleted(InstanceTemplate))
    )
    tpl = result.scalar_one_or_none()
    if not tpl:
        raise NotFoundError("AI 员工模板不存在")
    return tpl


def _parse_skill_slugs(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []


async def _resolve_skill_refs(db: AsyncSession, slugs: list[str]) -> list[SkillRef]:
    if not slugs:
        return []
    result = await db.execute(
        select(Skill).where(Skill.slug.in_(slugs), not_deleted(Skill))
    )
    skill_map = {g.slug: g for g in result.scalars().all()}
    return [
        SkillRef(
            slug=s,
            name=skill_map[s].name if s in skill_map else s,
            short_description=skill_map[s].short_description if s in skill_map else None,
            category=skill_map[s].category if s in skill_map else None,
            icon=skill_map[s].icon if s in skill_map else None,
        )
        for s in slugs
    ]


async def _resolve_item_refs(
    db: AsyncSession, items: list[TemplateItem],
) -> list[TemplateItemRef]:
    if not items:
        return []

    skill_slugs = [i.item_slug for i in items if i.item_type == "skill"]

    skill_map: dict[str, Skill] = {}
    if skill_slugs:
        res = await db.execute(
            select(Skill).where(Skill.slug.in_(skill_slugs), not_deleted(Skill))
        )
        skill_map = {g.slug: g for g in res.scalars().all()}

    refs: list[TemplateItemRef] = []
    for item in items:
        if item.item_type == "skill":
            g = skill_map.get(item.item_slug)
            refs.append(TemplateItemRef(
                type="skill",
                slug=item.item_slug,
                name=g.name if g else item.item_slug,
                short_description=g.short_description if g else None,
                icon=g.icon if g else None,
            ))
        else:
            refs.append(TemplateItemRef(
                type=item.item_type,
                slug=item.item_slug,
                name=item.item_slug,
            ))
    return refs


async def _get_template_items(db: AsyncSession, template_id: str) -> list[TemplateItem]:
    result = await db.execute(
        select(TemplateItem)
        .where(TemplateItem.template_id == template_id, not_deleted(TemplateItem))
        .order_by(TemplateItem.sort_order)
    )
    return list(result.scalars().all())


async def _write_template_items(
    db: AsyncSession, template_id: str, inputs: list[TemplateItemInput],
) -> None:
    for idx, inp in enumerate(inputs):
        db.add(TemplateItem(
            template_id=template_id,
            item_type=inp.type,
            item_slug=inp.slug,
            sort_order=idx,
        ))


async def _soft_delete_template_items(db: AsyncSession, template_id: str) -> None:
    existing = await _get_template_items(db, template_id)
    for item in existing:
        item.soft_delete()


def _template_to_info(
    tpl: InstanceTemplate,
    skills: list[SkillRef] | None = None,
    item_refs: list[TemplateItemRef] | None = None,
) -> InstanceTemplateInfo:
    items = item_refs or []
    skill_slugs_from_items = [r.slug for r in items if r.type == "skill"]
    legacy_slugs = skill_slugs_from_items if items else _parse_skill_slugs(tpl.skill_slugs)

    return InstanceTemplateInfo(
        id=tpl.id,
        name=tpl.name,
        slug=tpl.slug,
        description=tpl.description,
        short_description=tpl.short_description,
        icon=tpl.icon,
        skill_slugs=legacy_slugs,
        skills=skills or [],
        items=items,
        source_instance_id=tpl.source_instance_id,
        is_published=tpl.is_published,
        is_featured=tpl.is_featured,
        use_count=tpl.use_count,
        created_by=tpl.created_by,
        created_at=tpl.created_at,
        category=tpl.category,
        version=tpl.version,
        author=tpl.author,
        maturity=tpl.maturity,
        tags=tpl.tags or [],
        spec_summary=_spec_summary(tpl),
    )


def _spec_summary(tpl: InstanceTemplate):
    """列表页只带摘要，整份 spec 留给详情页取。解析失败不该让列表整个挂掉。"""
    from app.services.agent_template_service import load_spec

    spec = load_spec(tpl)
    if spec is None:
        return None
    from app.schemas.agent_template_spec import summarize_spec
    return summarize_spec(spec)


async def list_templates(
    db: AsyncSession,
    *,
    visibility: str | None = None,
    keyword: str | None = None,
    featured_only: bool = False,
    category: str | None = None,
    author: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[InstanceTemplateInfo], int]:
    q = select(InstanceTemplate).where(not_deleted(InstanceTemplate), InstanceTemplate.is_published.is_(True))
    if visibility in ("org_private", "public"):
        q = q.where(InstanceTemplate.visibility == visibility)
    if keyword:
        like = f"%{keyword}%"
        q = q.where(InstanceTemplate.name.ilike(like) | InstanceTemplate.description.ilike(like))
    if featured_only:
        q = q.where(InstanceTemplate.is_featured.is_(True))
    if category:
        q = q.where(InstanceTemplate.category == category)
    if author:
        q = q.where(InstanceTemplate.author == author)

    count_q = select(func.count()).select_from(q.subquery())
    total = (await db.execute(count_q)).scalar() or 0

    q = q.order_by(InstanceTemplate.use_count.desc(), InstanceTemplate.created_at.desc())
    q = q.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(q)
    templates = result.scalars().all()

    items_list = [_template_to_info(t) for t in templates]
    return items_list, total


async def get_template(db: AsyncSession, template_id: str) -> InstanceTemplateInfo:
    tpl = await _get_template_model(db, template_id)
    ti_list = await _get_template_items(db, template_id)
    if ti_list:
        item_refs = await _resolve_item_refs(db, ti_list)
        skill_slugs = [r.slug for r in item_refs if r.type == "skill"]
        skills = await _resolve_skill_refs(db, skill_slugs)
        return _template_to_info(tpl, skills, item_refs)

    slugs = _parse_skill_slugs(tpl.skill_slugs)
    skills = await _resolve_skill_refs(db, slugs)
    return _template_to_info(tpl, skills)


async def preflight_template(
    db: AsyncSession,
    template_id: str,
    *,
    runtime: str | None = None,
    spec_key: str | None = None,
) -> dict:
    """模板就绪检查。旧版模板（无 spec）直接判通过，没有可检查的内容。"""
    from app.schemas.deploy import PrecheckResult
    from app.services.agent_template_service import load_spec, preflight

    tpl = await _get_template_model(db, template_id)
    spec = load_spec(tpl)
    if spec is None:
        return PrecheckResult(passed=True, items=[]).model_dump(mode="json")

    items = await preflight(
        db, spec, runtime=runtime, spec_key=spec_key,
    )
    return PrecheckResult(
        passed=all(i.status != "fail" for i in items), items=items,
    ).model_dump(mode="json")


async def get_template_skill_slugs(
    db: AsyncSession, template_id: str,
) -> list[str]:
    tpl = await _get_template_model(db, template_id)
    ti_list = await _get_template_items(db, template_id)
    if not ti_list:
        return _parse_skill_slugs(tpl.skill_slugs)

    all_slugs: list[str] = []
    for item in ti_list:
        if item.item_type == "skill":
            all_slugs.append(item.item_slug)

    seen: set[str] = set()
    deduped: list[str] = []
    for s in all_slugs:
        if s not in seen:
            seen.add(s)
            deduped.append(s)
    return deduped


async def create_template(
    db: AsyncSession,
    req: InstanceTemplateCreate,
    user_id: str,
) -> InstanceTemplateInfo:
    existing = await db.execute(
        select(InstanceTemplate).where(
            InstanceTemplate.slug == req.slug,
            not_deleted(InstanceTemplate),
        )
    )
    if existing.scalar_one_or_none():
        raise ConflictError(f"\u6a21\u677f slug '{req.slug}' \u5df2\u5b58\u5728")

    items_input = req.items
    if not items_input and req.skill_slugs:
        items_input = [TemplateItemInput(type="skill", slug=s) for s in req.skill_slugs]

    tpl = InstanceTemplate(
        name=req.name,
        slug=req.slug,
        description=req.description,
        short_description=req.short_description,
        icon=req.icon,
        skill_slugs=json.dumps([i.slug for i in items_input if i.type == "skill"]) if items_input else "[]",
        created_by=user_id,
    )
    db.add(tpl)
    await db.flush()

    if items_input:
        await _write_template_items(db, tpl.id, items_input)

    await db.commit()
    await db.refresh(tpl)

    ti_list = await _get_template_items(db, tpl.id)
    item_refs = await _resolve_item_refs(db, ti_list)
    skill_slugs = [r.slug for r in item_refs if r.type == "skill"]
    skills = await _resolve_skill_refs(db, skill_slugs)
    return _template_to_info(tpl, skills, item_refs)


async def create_from_instance(
    db: AsyncSession,
    instance_id: str,
    req: InstanceTemplateFromInstance,
    user_id: str,
) -> InstanceTemplateInfo:
    inst = await db.execute(
        select(Instance).where(
            Instance.id == instance_id,
            not_deleted(Instance),
        )
    )
    if not inst.scalar_one_or_none():
        raise NotFoundError("实例不存在")

    existing = await db.execute(
        select(InstanceTemplate).where(
            InstanceTemplate.slug == req.slug,
            not_deleted(InstanceTemplate),
        )
    )
    if existing.scalar_one_or_none():
        raise ConflictError(f"\u6a21\u677f slug '{req.slug}' \u5df2\u5b58\u5728")

    ig_result = await db.execute(
        select(Skill.slug).join(InstanceSkill, InstanceSkill.skill_id == Skill.id).where(
            InstanceSkill.instance_id == instance_id,
            InstanceSkill.status == "installed",
            not_deleted(InstanceSkill),
            not_deleted(Skill),
        )
    )
    skill_slugs = [row[0] for row in ig_result.all()]

    tpl = InstanceTemplate(
        name=req.name,
        slug=req.slug,
        description=req.description,
        short_description=req.short_description,
        icon=req.icon,
        skill_slugs=json.dumps(skill_slugs),
        source_instance_id=instance_id,
        created_by=user_id,
    )
    db.add(tpl)
    await db.flush()

    items_input = [TemplateItemInput(type="skill", slug=s) for s in skill_slugs]
    await _write_template_items(db, tpl.id, items_input)

    await db.commit()
    await db.refresh(tpl)

    ti_list = await _get_template_items(db, tpl.id)
    item_refs = await _resolve_item_refs(db, ti_list)
    skills = await _resolve_skill_refs(db, skill_slugs)
    return _template_to_info(tpl, skills, item_refs)


async def update_template(
    db: AsyncSession,
    template_id: str,
    req: InstanceTemplateUpdate,
) -> InstanceTemplateInfo:
    tpl = await _get_template_model(db, template_id)
    if req.name is not None:
        tpl.name = req.name
    if req.description is not None:
        tpl.description = req.description
    if req.short_description is not None:
        tpl.short_description = req.short_description
    if req.icon is not None:
        tpl.icon = req.icon

    items_input = req.items
    if items_input is None and req.skill_slugs is not None:
        items_input = [TemplateItemInput(type="skill", slug=s) for s in req.skill_slugs]

    if items_input is not None:
        await _soft_delete_template_items(db, template_id)
        await _write_template_items(db, template_id, items_input)
        tpl.skill_slugs = json.dumps([i.slug for i in items_input if i.type == "skill"])

    await db.commit()
    await db.refresh(tpl)

    ti_list = await _get_template_items(db, template_id)
    item_refs = await _resolve_item_refs(db, ti_list)
    skill_slugs = [r.slug for r in item_refs if r.type == "skill"]
    skills = await _resolve_skill_refs(db, skill_slugs)
    return _template_to_info(tpl, skills, item_refs)


async def delete_template(db: AsyncSession, template_id: str) -> dict:
    tpl = await _get_template_model(db, template_id)
    await _soft_delete_template_items(db, template_id)
    tpl.soft_delete()
    await db.commit()
    return {"deleted": True}


async def increment_use_count(db: AsyncSession, template_id: str) -> None:
    result = await db.execute(
        select(InstanceTemplate).where(InstanceTemplate.id == template_id, not_deleted(InstanceTemplate))
    )
    tpl = result.scalar_one_or_none()
    if tpl:
        tpl.use_count = (tpl.use_count or 0) + 1
        await db.commit()
