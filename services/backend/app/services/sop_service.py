"""SOP service layer — CRUD, publish (compile), and install operations."""

from __future__ import annotations

import json
import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, NotFoundError
from app.models.base import not_deleted
from app.models.skill import Skill, SkillSource
from app.models.sop import Sop, SopEdge, SopNode
from app.schemas.skill import SkillCreateRequest
from app.schemas.sop import (
    SopCreateRequest,
    SopEdgeCreate,
    SopEdgeInfo,
    SopInfo,
    SopListItem,
    SopNodeCreate,
    SopNodeInfo,
    SopUpdateRequest,
)
from app.services import skill_service
from app.services.sop_compiler import compile_sop_to_skill_md

logger = logging.getLogger(__name__)


# -- helpers --


def _json_dumps(value) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False)


def _json_loads_list(raw: str | None) -> list:
    if not raw:
        return []
    try:
        result = json.loads(raw)
        return result if isinstance(result, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def _json_loads_dict(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        result = json.loads(raw)
        return result if isinstance(result, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _build_sop_info(
    sop: Sop,
    nodes: list[SopNode],
    edges: list[SopEdge],
) -> SopInfo:
    """Manually assemble SopInfo from ORM objects (cross-table, no relationship)."""
    return SopInfo(
        id=sop.id,
        name=sop.name,
        slug=sop.slug,
        description=sop.description,
        org_id=sop.org_id,
        status=sop.status,
        version=sop.version,
        created_by=sop.created_by,
        compiled_skill_id=sop.compiled_skill_id,
        trigger_intents=_json_loads_list(sop.trigger_intents),
        goal=_json_loads_list(sop.goal),
        required_info=_json_loads_list(sop.required_info),
        start_node_id=sop.start_node_id,
        terminal_node_ids=_json_loads_list(sop.terminal_node_ids),
        nodes=[
            SopNodeInfo(
                id=n.id,
                sop_id=n.sop_id,
                node_id=n.node_id,
                type=n.type,
                name=n.name,
                instruction=n.instruction,
                optional=n.optional,
                condition=n.condition,
                expected_user_info=_json_loads_list(n.expected_user_info),
                allowed_actions=_json_loads_list(n.allowed_actions),
                knowledge_scope=_json_loads_dict(n.knowledge_scope),
                retry_policy=_json_loads_dict(n.retry_policy),
                extra_metadata=_json_loads_dict(n.extra_metadata),
                sort_order=n.sort_order,
            )
            for n in nodes
        ],
        edges=[
            SopEdgeInfo(
                id=e.id,
                sop_id=e.sop_id,
                source_node_id=e.source_node_id,
                next_node_id=e.next_node_id,
                condition=e.condition,
                priority=e.priority,
                label=e.label,
            )
            for e in edges
        ],
        created_at=sop.created_at,
        updated_at=sop.updated_at,
    )


async def _load_sop_info(db: AsyncSession, sop_id: str) -> SopInfo:
    """Load a SOP with its nodes and edges, return as SopInfo."""
    sop = await db.get(Sop, sop_id)
    if not sop or sop.deleted_at is not None:
        raise NotFoundError(
            message=f"SOP '{sop_id}' 不存在",
            message_key="errors.sop.not_found",
        )

    nodes_result = await db.execute(
        select(SopNode)
        .where(SopNode.sop_id == sop_id, not_deleted(SopNode))
        .order_by(SopNode.sort_order)
    )
    edges_result = await db.execute(
        select(SopEdge)
        .where(SopEdge.sop_id == sop_id, not_deleted(SopEdge))
        .order_by(SopEdge.priority)
    )

    return _build_sop_info(
        sop,
        nodes_result.scalars().all(),
        edges_result.scalars().all(),
    )


# -- CRUD --


async def create_sop(
    db: AsyncSession, req: SopCreateRequest, user_id: str
) -> SopInfo:
    """Create a new SOP with nodes and edges."""
    sop = Sop(
        name=req.name,
        slug=req.slug,
        description=req.description,
        created_by=user_id,
        status="draft",
        version="1.0.0",
        trigger_intents=_json_dumps(req.trigger_intents),
        goal=_json_dumps(req.goal),
        required_info=_json_dumps(req.required_info),
        start_node_id=req.start_node_id,
        terminal_node_ids=_json_dumps(req.terminal_node_ids),
    )
    db.add(sop)
    await db.flush()

    for idx, node_req in enumerate(req.nodes):
        node = _create_node_from_req(sop.id, node_req, idx)
        db.add(node)
    for edge_req in req.edges:
        edge = _create_edge_from_req(sop.id, edge_req)
        db.add(edge)

    await db.commit()
    return await _load_sop_info(db, sop.id)


async def update_sop(
    db: AsyncSession, sop_id: str, req: SopUpdateRequest
) -> SopInfo:
    """Update a SOP — full replace of nodes and edges."""
    sop = await db.get(Sop, sop_id)
    if not sop or sop.deleted_at is not None:
        raise NotFoundError(
            message=f"SOP '{sop_id}' 不存在",
            message_key="errors.sop.not_found",
        )

    # Update scalar fields
    if req.name is not None:
        sop.name = req.name
    if req.description is not None:
        sop.description = req.description
    if req.trigger_intents is not None:
        sop.trigger_intents = _json_dumps(req.trigger_intents)
    if req.goal is not None:
        sop.goal = _json_dumps(req.goal)
    if req.required_info is not None:
        sop.required_info = _json_dumps(req.required_info)
    if req.start_node_id is not None:
        sop.start_node_id = req.start_node_id
    if req.terminal_node_ids is not None:
        sop.terminal_node_ids = _json_dumps(req.terminal_node_ids)

    # Full replace nodes if provided
    if req.nodes is not None:
        await _soft_delete_children(db, sop_id, SopNode)
        for idx, node_req in enumerate(req.nodes):
            node = _create_node_from_req(sop_id, node_req, idx)
            db.add(node)

    # Full replace edges if provided
    if req.edges is not None:
        await _soft_delete_children(db, sop_id, SopEdge)
        for edge_req in req.edges:
            edge = _create_edge_from_req(sop_id, edge_req)
            db.add(edge)

    await db.commit()
    return await _load_sop_info(db, sop_id)


async def get_sop(db: AsyncSession, sop_id: str) -> SopInfo:
    """Get SOP with nodes and edges."""
    return await _load_sop_info(db, sop_id)


async def list_sops(
    db: AsyncSession,
    page: int = 1,
    page_size: int = 20,
    status: str | None = None,
) -> tuple[list[SopListItem], int]:
    """List SOPs with pagination."""
    query = select(Sop).where(not_deleted(Sop))
    if status:
        query = query.where(Sop.status == status)
    query = query.order_by(Sop.updated_at.desc())

    # Count
    count_query = select(func.count()).select_from(Sop).where(not_deleted(Sop))
    if status:
        count_query = count_query.where(Sop.status == status)
    total = (await db.execute(count_query)).scalar() or 0

    # Paginate
    offset = (page - 1) * page_size
    result = await db.execute(
        query.offset(offset).limit(page_size)
    )
    sops = result.scalars().all()

    # Node counts
    items: list[SopListItem] = []
    for sop in sops:
        node_count_q = select(func.count()).select_from(SopNode).where(
            SopNode.sop_id == sop.id, not_deleted(SopNode)
        )
        node_count = (await db.execute(node_count_q)).scalar() or 0
        items.append(SopListItem(
            id=sop.id,
            name=sop.name,
            slug=sop.slug,
            description=sop.description,
            status=sop.status,
            version=sop.version,
            compiled_skill_id=sop.compiled_skill_id,
            node_count=node_count,
            created_at=sop.created_at,
            updated_at=sop.updated_at,
        ))

    return items, total


async def soft_delete_sop(db: AsyncSession, sop_id: str) -> None:
    """Soft delete a SOP and its children + compiled skill."""
    sop = await db.get(Sop, sop_id)
    if not sop or sop.deleted_at is not None:
        raise NotFoundError(
            message=f"SOP '{sop_id}' 不存在",
            message_key="errors.sop.not_found",
        )

    # Soft delete children
    await _soft_delete_children(db, sop_id, SopNode)
    await _soft_delete_children(db, sop_id, SopEdge)

    # Soft delete compiled skill
    if sop.compiled_skill_id:
        skill = await db.get(Skill, sop.compiled_skill_id)
        if skill and skill.deleted_at is None:
            skill.soft_delete()

    sop.soft_delete()
    await db.commit()


# -- Publish (compile) --


async def publish_sop(db: AsyncSession, sop_id: str) -> SopInfo:
    """Publish a SOP — compile to SKILL.md and create/update Skill record."""
    sop_info = await _load_sop_info(db, sop_id)

    try:
        skill_md, short_desc = compile_sop_to_skill_md(sop_info)
    except Exception as e:
        logger.error("publish_sop: compile failed for %s: %s", sop_id, e)
        raise BadRequestError(
            message=f"编译失败: {e}",
            message_key="errors.sop.compile_failed",
        )

    skill_slug = f"sop-{sop_info.slug}"
    manifest = {
        "skill": {
            "name": skill_slug,
            "files": [{"path": "SKILL.md", "content": skill_md}],
        }
    }

    sop = await db.get(Sop, sop_id)
    if sop is None:
        raise NotFoundError(
            message=f"SOP '{sop_id}' 不存在",
            message_key="errors.sop.not_found",
        )

    if sop.compiled_skill_id:
        # Update existing skill
        skill = await db.get(Skill, sop.compiled_skill_id)
        if skill and skill.deleted_at is None:
            skill.manifest = json.dumps(manifest, ensure_ascii=False)
            skill.short_description = short_desc
            skill.description = sop_info.description or short_desc
        else:
            # Skill was deleted, create new
            await _create_compiled_skill(db, sop, skill_slug, short_desc, manifest)
    else:
        await _create_compiled_skill(db, sop, skill_slug, short_desc, manifest)

    sop.status = "published"
    await db.commit()
    await db.refresh(sop)

    return await _load_sop_info(db, sop_id)


async def preview_sop(db: AsyncSession, sop_id: str) -> tuple[str, str]:
    """Preview the compiled SKILL.md without persisting."""
    sop_info = await _load_sop_info(db, sop_id)
    return compile_sop_to_skill_md(sop_info)


# -- Install --


async def install_sop_to_instance(
    db: AsyncSession, sop_id: str, instance_id: str
) -> dict:
    """Install a SOP's compiled skill to an instance."""
    sop = await db.get(Sop, sop_id)
    if not sop or sop.deleted_at is not None:
        raise NotFoundError(
            message=f"SOP '{sop_id}' 不存在",
            message_key="errors.sop.not_found",
        )

    if not sop.compiled_skill_id:
        raise BadRequestError(
            message="SOP 尚未发布，请先发布再安装",
            message_key="errors.sop.not_published",
        )

    if sop.status != "published":
        raise BadRequestError(
            message="SOP 状态不是 published，无法安装",
            message_key="errors.sop.not_published",
        )

    skill_slug = f"sop-{sop.slug}"
    await skill_service.install_skill_prerestart(instance_id, skill_slug)
    return {
        "sop_id": sop_id,
        "instance_id": instance_id,
        "skill_slug": skill_slug,
        "installed": True,
    }


# -- internal helpers --


def _create_node_from_req(
    sop_id: str, req: SopNodeCreate, sort_order: int = 0
) -> SopNode:
    return SopNode(
        sop_id=sop_id,
        node_id=req.node_id,
        type=req.type,
        name=req.name,
        instruction=req.instruction,
        optional=req.optional,
        condition=req.condition,
        expected_user_info=_json_dumps(req.expected_user_info),
        allowed_actions=_json_dumps(req.allowed_actions),
        knowledge_scope=_json_dumps(req.knowledge_scope),
        retry_policy=_json_dumps(req.retry_policy),
        extra_metadata=_json_dumps(req.extra_metadata),
        sort_order=sort_order,
    )


def _create_edge_from_req(sop_id: str, req: SopEdgeCreate) -> SopEdge:
    return SopEdge(
        sop_id=sop_id,
        source_node_id=req.source_node_id,
        next_node_id=req.next_node_id,
        condition=req.condition,
        priority=req.priority,
        label=req.label,
    )


async def _soft_delete_children(
    db: AsyncSession, sop_id: str, model: type
) -> None:
    """Soft delete all children of a SOP."""
    result = await db.execute(
        select(model).where(model.sop_id == sop_id, not_deleted(model))
    )
    for child in result.scalars().all():
        child.soft_delete()


async def _create_compiled_skill(
    db: AsyncSession,
    sop: Sop,
    skill_slug: str,
    short_desc: str,
    manifest: dict,
) -> None:
    """Create a new Skill record from compiled SOP."""
    skill_req = SkillCreateRequest(
        name=sop.name,
        slug=skill_slug,
        description=sop.description or short_desc,
        short_description=short_desc,
        source=SkillSource.sop.value,
        version=sop.version,
        manifest=manifest,
        is_published=True,
    )
    skill = Skill(
        name=skill_req.name,
        slug=skill_req.slug,
        description=skill_req.description,
        short_description=skill_req.short_description,
        source=skill_req.source,
        version=skill_req.version,
        manifest=json.dumps(manifest, ensure_ascii=False),
        is_published=True,
        created_by=sop.created_by,
    )
    db.add(skill)
    await db.flush()
    sop.compiled_skill_id = skill.id


# -- Instance SOP query --


async def list_instance_sops(db: AsyncSession, instance_id: str) -> list[dict]:
    """List SOPs installed on an instance.

    Joins InstanceSkill → Skill → Sop to get SOP metadata.
    Only returns Skills with source='sop' (SOP compiled products).
    """
    from app.models.skill import InstanceSkill

    result = await db.execute(
        select(InstanceSkill, Skill, Sop)
        .join(Skill, InstanceSkill.skill_id == Skill.id)
        .outerjoin(Sop, Sop.compiled_skill_id == Skill.id)
        .where(
            InstanceSkill.instance_id == instance_id,
            not_deleted(InstanceSkill),
            Skill.deleted_at.is_(None),
            Skill.source == SkillSource.sop.value,
        )
        .order_by(InstanceSkill.created_at.desc())
    )

    items: list[dict] = []
    for ig, skill, sop in result.all():
        sop_slug = skill.slug.removeprefix("sop-") if skill.slug else ""
        items.append({
            "instance_skill_id": ig.id,
            "skill_id": skill.id,
            "sop_id": sop.id if sop else None,
            "sop_name": sop.name if sop else skill.name,
            "sop_slug": sop.slug if sop else sop_slug,
            "sop_description": sop.description if sop else skill.description,
            "version": skill.version or "1.0.0",
            "status": ig.status,
            "installed_at": ig.installed_at,
        })
    return items
