"""Workspace CRUD + Agent management + Blackboard service."""

import base64
import binascii
import json
import logging
import re
from collections.abc import Sequence
from datetime import datetime
from typing import Literal

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.dialects.postgresql import asyncpg as pg_asyncpg
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError
from app.models.blackboard import Blackboard
from app.models.blackboard_file import BlackboardFile
from app.models.blackboard_post import BlackboardPost
from app.models.blackboard_reply import BlackboardReply
from app.models.instance import Instance
from app.models.post_read import PostRead
from app.models.workspace import Workspace
from app.models.workspace_agent import WorkspaceAgent
from app.models.workspace_member import WorkspaceMember, WorkspaceRole
from app.models.workspace_objective import WorkspaceObjective
from app.models.workspace_schedule import WorkspaceSchedule
from app.models.workspace_task import WorkspaceTask
from app.schemas.workspace import (
    AcceptanceItem,
    AddAgentRequest,
    AgentBrief,
    BlackboardInfo,
    BlackboardSectionPatch,
    BlackboardUpdate,
    FileInfo,
    FileWriteRequest,
    MentionInfo,
    MkdirRequest,
    ObjectiveCreate,
    ObjectiveInfo,
    ObjectiveUpdate,
    PostCreate,
    PostInfo,
    PostListItem,
    PostUpdate,
    ReplyCreate,
    ReplyInfo,
    TaskBrief,
    TaskCreate,
    TaskInfo,
    TaskUpdate,
    UpdateAgentRequest,
    WorkspaceCreate,
    WorkspaceInfo,
    WorkspaceListItem,
    WorkspaceMemberInfo,
    WorkspaceUpdate,
)
from app.services import storage_service
from app.services.runtime import node_card as node_card_service
from app.services.workspace_defaults import (
    DEFAULT_WORKSPACE_SCHEDULE_MESSAGE,
    DEFAULT_WORKSPACE_SCHEDULE_NAME,
)

logger = logging.getLogger(__name__)

def _agent_for_broadcast(inst: Instance, wa: WorkspaceAgent):
    """Object with agent_display_name for broadcast helpers that expect inst."""
    return type("_AgentDisplay", (), {
        "id": inst.id,
        "name": inst.name,
        "agent_display_name": wa.display_name,
    })()


def _agent_brief(inst: Instance, wa: WorkspaceAgent) -> AgentBrief:
    from app.services.tunnel import tunnel_adapter
    return AgentBrief(
        instance_id=inst.id,
        name=inst.name,
        display_name=wa.display_name,
        label=wa.label,
        slug=inst.slug,
        status=inst.status,
        sse_connected=inst.id in tunnel_adapter.connected_instances,
        theme_color=wa.theme_color,
    )


# ── Workspace CRUD ───────────────────────────────────

async def create_workspace(db: AsyncSession, user_id: str, data: WorkspaceCreate, project_id: str | None = None) -> WorkspaceInfo:
    from app.models.cluster import Cluster
    cluster_result = await db.execute(
        select(Cluster).where(
            Cluster.id == data.cluster_id,
            Cluster.deleted_at.is_(None),
        )
    )
    cluster = cluster_result.scalar_one_or_none()
    if cluster is None:
        raise ValueError("集群不存在")

    ws = Workspace(
        name=data.name,
        description=data.description,
        color=data.color,
        icon=data.icon,
        created_by=user_id,
        cluster_id=data.cluster_id,
        project_id=project_id,
    )
    db.add(ws)
    await db.flush()

    bb = Blackboard(workspace_id=ws.id)
    db.add(bb)

    await node_card_service.create_node_card(
        db,
        node_type="blackboard",
        node_id=bb.id if bb.id else ws.id,
        workspace_id=ws.id,
        hex_q=0,
        hex_r=0,
        name="Blackboard",
    )

    member = WorkspaceMember(workspace_id=ws.id, user_id=user_id, role=WorkspaceRole.owner, is_admin=True)
    db.add(member)

    schedule = WorkspaceSchedule(
        workspace_id=ws.id,
        name=DEFAULT_WORKSPACE_SCHEDULE_NAME,
        cron_expr="0 */4 * * *",
        message_template=DEFAULT_WORKSPACE_SCHEDULE_MESSAGE,
        is_active=False,
    )
    db.add(schedule)

    await db.commit()
    await db.refresh(ws)

    if data.template_id:
        await _apply_template_to_workspace(db, ws.id, data.template_id, user_id)
        ws.source_template_id = data.template_id
        await db.commit()
        await db.refresh(ws)

    return WorkspaceInfo(
        id=ws.id, name=ws.name, description=ws.description,
        color=ws.color, icon=ws.icon, created_by=ws.created_by,
        cluster_id=ws.cluster_id, project_id=ws.project_id,
        coordinator_instance_id=ws.coordinator_instance_id,
        source_template_id=ws.source_template_id,
        agent_count=0, agents=[], created_at=ws.created_at, updated_at=ws.updated_at,
    )


async def _apply_template_to_workspace(
    db: AsyncSession, workspace_id: str, template_id: str, user_id: str,
) -> None:
    """根据模板恢复工作区卡片。"""
    import uuid

    from app.models.base import not_deleted
    from app.models.workspace_template import WorkspaceTemplate
    from app.services.runtime import node_card as node_card_service

    result = await db.execute(
        select(WorkspaceTemplate).where(
            WorkspaceTemplate.id == template_id,
            not_deleted(WorkspaceTemplate),
        )
    )
    tpl = result.scalar_one_or_none()
    if tpl is None:
        logger.warning("Workspace template %s not found, skipping", template_id)
        return

    topo = tpl.topology_snapshot or {}
    bb_snap = tpl.blackboard_snapshot or {}

    for node in topo.get("nodes", []):
        if node.get("node_type") == "corridor":
            node_id = str(uuid.uuid4())
            await node_card_service.create_node_card(
                db,
                node_type="corridor",
                node_id=node_id,
                workspace_id=workspace_id,
                hex_q=node.get("hex_q", 0),
                hex_r=node.get("hex_r", 0),
                name=node.get("display_name", ""),
            )

    await db.flush()


    if "content" in bb_snap:
        bb_result = await db.execute(
            select(Blackboard).where(
                Blackboard.workspace_id == workspace_id,
                not_deleted(Blackboard),
            )
        )
        bb_row = bb_result.scalar_one_or_none()
        if bb_row:
            bb_row.content = bb_snap["content"]

    await db.commit()


async def apply_internal_deploy_topology(
    db: AsyncSession,
    workspace_id: str,
    user_id: str,
    topo_snap: dict,
    human_specs: list[dict],
) -> None:
    """部署模板时恢复筛选后的工作区卡片。

    Dual-writes to legacy tables (corridor_hexes/human_hexes) AND node_cards so that
    existing CRUD endpoints and _is_hex_occupied checks keep working while _build_hex_map
    (which short-circuits on node_cards) also sees the data.
    """
    import uuid

    from app.services.runtime import node_card as node_card_service

    for node in topo_snap.get("nodes", []):
        if node.get("node_type") == "corridor":
            node_id = str(uuid.uuid4())
            await node_card_service.create_node_card(
                db,
                node_type="corridor",
                node_id=node_id,
                workspace_id=workspace_id,
                hex_q=node.get("hex_q", 0),
                hex_r=node.get("hex_r", 0),
                name=node.get("display_name", ""),
            )

    for spec in human_specs:
        node_id = str(uuid.uuid4())
        await node_card_service.create_node_card(
            db,
            node_type="human",
            node_id=node_id,
            workspace_id=workspace_id,
            hex_q=spec.get("hex_q", 0),
            hex_r=spec.get("hex_r", 0),
            name=spec.get("display_name", ""),
            metadata={
                "user_id": user_id,
                "display_color": spec.get("display_color", "#f59e0b"),
                "channel_type": spec.get("channel_type"),
                "channel_config": spec.get("channel_config"),
            },
        )

    await db.flush()


    await db.commit()


async def list_workspaces(
    db: AsyncSession, user_id: str | None = None,
    project_id: str | None = None,
) -> list[WorkspaceListItem]:
    """列出非工作台的工作区，可按创建者/项目收窄。

    不再按 ``is_temporary`` 过滤：调度建的群现在建出来就是正式群，用户不用再点
    一次「保存为群组」才看得到它。控制列表长度的是 ``archived_at`` —— N 天没有
    新消息的群由 ``services/dispatch/group_archive`` 收起来（数据不删）。
    """
    stmt = select(Workspace).where(
        Workspace.is_workbench.is_(False),
        Workspace.archived_at.is_(None),
        Workspace.deleted_at.is_(None),
    )

    if project_id:
        # 包含属于当前项目的群组，以及未归属任何项目的群组（项目作用域引入前创建的）
        stmt = stmt.where(
            or_(Workspace.project_id == project_id, Workspace.project_id.is_(None))
        )

    if user_id:
        from app.models.user import User
        user_role = (await db.execute(
            select(User.role).where(User.id == user_id, User.deleted_at.is_(None))
        )).scalar_one_or_none()

        if user_role != "admin":
            member_ws_ids = select(WorkspaceMember.workspace_id).where(
                WorkspaceMember.user_id == user_id,
                WorkspaceMember.deleted_at.is_(None),
            )
            stmt = stmt.where(Workspace.id.in_(member_ws_ids))

    result = await db.execute(stmt.order_by(Workspace.created_at.desc()))
    workspaces = result.scalars().all()

    # 批量取每个群的最后消息时间，避免 N+1 查询。
    from app.models.workspace_message import WorkspaceMessage
    ws_ids = [ws.id for ws in workspaces]
    last_msg_map: dict[str, datetime] = {}
    if ws_ids:
        last_msg_result = await db.execute(
            select(
                WorkspaceMessage.workspace_id,
                func.max(WorkspaceMessage.created_at).label("last_at"),
            )
            .where(
                WorkspaceMessage.workspace_id.in_(ws_ids),
                WorkspaceMessage.deleted_at.is_(None),
            )
            .group_by(WorkspaceMessage.workspace_id)
        )
        last_msg_map = {row.workspace_id: row.last_at for row in last_msg_result}

    items = []
    for ws in workspaces:
        agents_result = await db.execute(
            select(Instance, WorkspaceAgent).join(
                WorkspaceAgent,
                (WorkspaceAgent.instance_id == Instance.id) & (WorkspaceAgent.deleted_at.is_(None)),
            ).where(
                WorkspaceAgent.workspace_id == ws.id,
                Instance.deleted_at.is_(None),
            ).order_by(WorkspaceAgent.created_at)
        )
        agents = agents_result.all()
        items.append(WorkspaceListItem(
            id=ws.id, name=ws.name, description=ws.description,
            color=ws.color, icon=ws.icon,
            cluster_id=ws.cluster_id, project_id=ws.project_id,
            coordinator_instance_id=ws.coordinator_instance_id,
            agent_count=len(agents),
            agents=[_agent_brief(inst, wa) for inst, wa in agents],
            created_at=ws.created_at,
            last_message_at=last_msg_map.get(ws.id),
        ))
    return items


async def resolve_default_reply_target(db: AsyncSession, workspace_id: str) -> str | None:
    """未 @ 任何人时的默认回复目标：群组负责人（TL）；未设置 TL 时回落最早加入的成员。"""
    coordinator_result = await db.execute(
        select(Workspace.coordinator_instance_id).where(
            Workspace.id == workspace_id, Workspace.deleted_at.is_(None),
        )
    )
    coordinator_id = coordinator_result.scalar_one_or_none()

    members_result = await db.execute(
        select(WorkspaceAgent.instance_id).join(
            Instance, Instance.id == WorkspaceAgent.instance_id,
        ).where(
            WorkspaceAgent.workspace_id == workspace_id,
            WorkspaceAgent.deleted_at.is_(None),
            Instance.deleted_at.is_(None),
        ).order_by(WorkspaceAgent.created_at)
    )
    member_ids = list(members_result.scalars().all())
    if coordinator_id and coordinator_id in member_ids:
        return coordinator_id
    return member_ids[0] if member_ids else None


async def set_coordinator(
    db: AsyncSession, workspace_id: str, instance_id: str,
) -> bool:
    """指定群组负责人（TL）。实例不是本办公室成员时返回 False，不做修改。

    ``add_agent`` 只在 TL 为空时把首位成员设为 TL，所以批量拉人建群后想让指定的
    某位当 TL，必须在全部成员加完后显式调用本函数覆盖。
    """
    is_member = (await db.execute(
        select(WorkspaceAgent.id).where(
            WorkspaceAgent.workspace_id == workspace_id,
            WorkspaceAgent.instance_id == instance_id,
            WorkspaceAgent.deleted_at.is_(None),
        )
    )).scalar_one_or_none() is not None
    if not is_member:
        return False

    await db.execute(
        update(Workspace).where(
            Workspace.id == workspace_id,
            Workspace.deleted_at.is_(None),
        ).values(coordinator_instance_id=instance_id)
    )
    await db.commit()
    return True


async def get_workspace(db: AsyncSession, workspace_id: str) -> WorkspaceInfo | None:
    result = await db.execute(
        select(Workspace).where(Workspace.id == workspace_id, Workspace.deleted_at.is_(None))
    )
    ws = result.scalar_one_or_none()
    if ws is None:
        return None

    agents_result = await db.execute(
        select(Instance, WorkspaceAgent).join(
            WorkspaceAgent,
            (WorkspaceAgent.instance_id == Instance.id) & (WorkspaceAgent.deleted_at.is_(None)),
        ).where(
            WorkspaceAgent.workspace_id == workspace_id,
            Instance.deleted_at.is_(None),
        ).order_by(WorkspaceAgent.created_at)
    )
    agents = agents_result.all()

    return WorkspaceInfo(
        id=ws.id, name=ws.name, description=ws.description,
        color=ws.color, icon=ws.icon, created_by=ws.created_by,
        cluster_id=ws.cluster_id, project_id=ws.project_id,
        coordinator_instance_id=ws.coordinator_instance_id,
        source_template_id=ws.source_template_id,
        agent_count=len(agents),
        agents=[_agent_brief(inst, wa) for inst, wa in agents],
        created_at=ws.created_at, updated_at=ws.updated_at,
    )


async def update_workspace(db: AsyncSession, workspace_id: str, data: WorkspaceUpdate) -> WorkspaceInfo | None:
    result = await db.execute(
        select(Workspace).where(Workspace.id == workspace_id, Workspace.deleted_at.is_(None))
    )
    ws = result.scalar_one_or_none()
    if ws is None:
        return None

    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(ws, field, value)
    await db.commit()
    return await get_workspace(db, workspace_id)


async def delete_workspace(db: AsyncSession, workspace_id: str) -> bool:
    result = await db.execute(
        select(Workspace).where(Workspace.id == workspace_id, Workspace.deleted_at.is_(None))
    )
    ws = result.scalar_one_or_none()
    if ws is None:
        return False

    # 级联软删除关联的 Agent 和 Member
    await db.execute(
        update(WorkspaceAgent)
        .where(
            WorkspaceAgent.workspace_id == workspace_id,
            WorkspaceAgent.deleted_at.is_(None),
        )
        .values(deleted_at=func.now())
    )
    await db.execute(
        update(WorkspaceMember)
        .where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.deleted_at.is_(None),
        )
        .values(deleted_at=func.now())
    )

    ws.soft_delete()
    await db.commit()
    return True


# ── Agent management ─────────────────────────────────

async def add_agent(db: AsyncSession, workspace_id: str, data: AddAgentRequest, user_id: str) -> AgentBrief:
    ws_result = await db.execute(
        select(Workspace.cluster_id).where(
            Workspace.id == workspace_id, Workspace.deleted_at.is_(None),
        )
    )
    ws_cluster_id = ws_result.scalar_one_or_none()

    result = await db.execute(
        select(Instance).where(Instance.id == data.instance_id, Instance.deleted_at.is_(None))
    )
    inst = result.scalar_one_or_none()
    if inst is None:
        raise ValueError("实例不存在")

    if ws_cluster_id is not None and inst.cluster_id != ws_cluster_id:
        raise ValueError("该员工不属于本办公室所在集群，无法加入")

    existing_wa = await db.execute(
        select(WorkspaceAgent).where(
            WorkspaceAgent.workspace_id == workspace_id,
            WorkspaceAgent.instance_id == data.instance_id,
            WorkspaceAgent.deleted_at.is_(None),
        )
    )
    if existing_wa.scalar_one_or_none():
        raise ValueError("该员工已在此办公室中")

    max_retries = 3

    for retry in range(max_retries):
        # WorkspaceAgent 已不存 hex 坐标（`06c6bc88`），但 node_cards 的位置唯一索引
        # 还在，卡片仍得占一个格子。调用方不能再指定位置，一律自动分配；撞了就重挑。
        occupied_map = await node_card_service.get_all_node_cards_map(
            db, workspace_id=workspace_id
        )
        hex_q, hex_r = _find_available_hex(set(occupied_map.keys()))

        try:
            async with db.begin_nested():
                wa = WorkspaceAgent(
                    workspace_id=workspace_id,
                    instance_id=inst.id,
                    display_name=data.display_name,
                )
                db.add(wa)
                await db.flush()

                await node_card_service.create_node_card(
                    db,
                    node_type="agent",
                    node_id=inst.id,
                    workspace_id=workspace_id,
                    hex_q=hex_q,
                    hex_r=hex_r,
                    name=data.display_name or inst.name,
                    metadata={"runtime": inst.runtime, "instance_id": inst.id},
                )
            break
        except IntegrityError as e:
            if isinstance(e.orig, pg_asyncpg.IntegrityError) and "uq_node_card_hex_pos" in str(e):
                if retry < max_retries - 1:
                    continue
                raise ValueError("无法找到可用位置，请稍后重试") from e
            raise


    await db.commit()
    await db.refresh(wa)
    await db.refresh(inst)

    if data.install_skill_slugs:
        from app.services.skill_service import install_skill_prerestart
        for slug in data.install_skill_slugs:
            try:
                await install_skill_prerestart(inst.id, slug)
            except Exception as e:
                logger.error("技能安装失败，回滚工作区加入: instance=%s skill=%s error=%s", inst.name, slug, e)
                wa.soft_delete()
                await db.commit()
                raise ValueError(f"技能 {slug} 安装失败: {e}") from e

    # 首位成员自动成为群组负责人（TL），未 @ 任何人的消息由其回复；后续可在群组管理中调整。
    await db.execute(
        update(Workspace).where(
            Workspace.id == workspace_id,
            Workspace.deleted_at.is_(None),
            Workspace.coordinator_instance_id.is_(None),
        ).values(coordinator_instance_id=inst.id)
    )

    from app.services import conversation_service
    await conversation_service.sync_conversations_and_notify_topology(workspace_id, db)
    await db.commit()

    try:
        await _deploy_channel_plugin(inst, db, workspace_id)
        # 只发「XX 已加入办公室」的系统提示，不再触发自我介绍：新成员一进群就
        # 先刷一段自述，把用户真正要看的任务内容顶下去，通用助手调度场景尤其明显
        # （群刚建好就冒出几段与目标无关的介绍）。
        await _broadcast_join_message(workspace_id, _agent_for_broadcast(inst, wa))
    except Exception as e:
        logger.error("add_agent post-commit steps failed (non-fatal): %s", e, exc_info=True)

    return _agent_brief(inst, wa)


async def invite_agent_idempotent(
    db: AsyncSession, workspace_id: str, instance_id: str, user_id: str,
) -> bool:
    """把员工拉进办公室，已在群里或失败都不抛，返回是否真的加了人。

    ``add_agent`` 自己会广播「XX 已加入办公室」的系统消息、并把首位成员设为 TL，
    这里只补一条 ``message:new`` 让群聊视图立刻 refetch 到新成员。

    调用方都是「拉不进也得把活派出去」的场景（调度建群后补人、通用助手转交给群外
    同事），所以异常一律吞掉记日志 —— 拉人失败不该让任务本身断在这一步。
    """
    try:
        await add_agent(db, workspace_id, AddAgentRequest(instance_id=instance_id), user_id)
    except ValueError as exc:
        logger.info(
            "invite_agent skipped ws=%s instance=%s: %s", workspace_id, instance_id, exc,
        )
        return False
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "invite_agent failed ws=%s instance=%s: %s", workspace_id, instance_id, exc,
        )
        return False
    try:
        from app.api.workspaces import broadcast_event
        broadcast_event(workspace_id, "message:new", {"workspace_id": workspace_id})
    except Exception:  # noqa: BLE001
        logger.debug("invite_agent: broadcast join refresh failed", exc_info=True)
    return True


async def list_recruitable_agents(
    db: AsyncSession,
    workspace_id: str,
    keyword: str | None = None,
    limit: int = 30,
) -> list[dict]:
    """列出可被招募进本办公室的组织内 AI 员工（同集群、未入群），附能力提示。

    供团队负责人(TL)在群内无人能处理任务时，发现并拉入合适的同事。
    能力提示仅做 DB 级（已装技能名），不触达 Pod 文件系统，便于批量列出。
    """
    from app.models.base import not_deleted
    from app.models.skill import InstanceSkill, InstanceSkillStatus, Skill

    cluster_id = (await db.execute(
        select(Workspace.cluster_id).where(
            Workspace.id == workspace_id, not_deleted(Workspace),
        )
    )).scalar_one_or_none()

    member_ids = set((await db.execute(
        select(WorkspaceAgent.instance_id).where(
            WorkspaceAgent.workspace_id == workspace_id,
            not_deleted(WorkspaceAgent),
        )
    )).scalars().all())

    q = select(Instance).where(not_deleted(Instance))
    if cluster_id is not None:
        q = q.where(Instance.cluster_id == cluster_id)
    q = q.order_by(Instance.created_at.desc())
    instances = [i for i in (await db.execute(q)).scalars().all() if i.id not in member_ids]

    if keyword and keyword.strip():
        kw = keyword.strip().lower()
        instances = [
            i for i in instances
            if kw in (i.agent_display_name or i.name or "").lower()
            or kw in (i.agent_description or "").lower()
            or kw in (i.agent_label or "").lower()
        ]
    instances = instances[:limit]

    skills_by_inst: dict[str, list[str]] = {}
    if instances:
        rows = (await db.execute(
            select(InstanceSkill.instance_id, Skill.name)
            .join(Skill, InstanceSkill.skill_id == Skill.id)
            .where(
                InstanceSkill.instance_id.in_([i.id for i in instances]),
                InstanceSkill.status == InstanceSkillStatus.installed,
                not_deleted(InstanceSkill),
                not_deleted(Skill),
            )
        )).all()
        for inst_id, skill_name in rows:
            skills_by_inst.setdefault(inst_id, []).append(skill_name)

    from app.services.tunnel import tunnel_adapter
    connected = tunnel_adapter.connected_instances
    return [
        {
            "id": i.id,
            "name": i.agent_display_name or i.name,
            "description": i.agent_description or i.agent_label or "",
            "skills": skills_by_inst.get(i.id, []),
            "online": i.id in connected,
        }
        for i in instances
    ]


def _spiral_next(index: int) -> tuple[int, int]:
    """Return the hex position for the Nth agent (0-indexed) using spiral layout."""
    if index == 0:
        return (1, 0)
    positions: list[tuple[int, int]] = []
    q, r, ring = 1, 0, 1
    directions = [(0, -1), (-1, 0), (-1, 1), (0, 1), (1, 0), (1, -1)]
    while len(positions) <= index:
        for dq, dr in directions:
            for _ in range(ring):
                if len(positions) > index:
                    break
                positions.append((q, r))
                q += dq
                r += dr
        ring += 1
        q += 1
    return positions[index]


_HEX_NEIGHBOR_OFFSETS = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, -1), (-1, 1)]


def _is_adjacent_to_occupied(pos: tuple[int, int], occupied: set[tuple[int, int]]) -> bool:
    q, r = pos
    return any((q + dq, r + dr) in occupied for dq, dr in _HEX_NEIGHBOR_OFFSETS)


def _find_available_hex(occupied: set[tuple[int, int]], start_index: int = 0) -> tuple[int, int]:
    """从可用坐标中优先选取靠近已有卡片的位置。
    """
    index = start_index
    spiral_fallback: tuple[int, int] | None = None
    scan_limit = start_index + len(occupied) * 7 + 50
    while index < scan_limit:
        pos = _spiral_next(index)
        if pos not in occupied:
            if not occupied or _is_adjacent_to_occupied(pos, occupied):
                return pos
            if spiral_fallback is None:
                spiral_fallback = pos
        index += 1

    for base in sorted(occupied):
        bq, br = base
        for dq, dr in _HEX_NEIGHBOR_OFFSETS:
            cand = (bq + dq, br + dr)
            if cand not in occupied:
                return cand

    if spiral_fallback is not None:
        return spiral_fallback
    while True:
        pos = _spiral_next(index)
        if pos not in occupied:
            return pos
        index += 1


async def remove_agent(db: AsyncSession, workspace_id: str, instance_id: str) -> bool:
    result = await db.execute(
        select(WorkspaceAgent, Instance).join(
            Instance,
            (Instance.id == WorkspaceAgent.instance_id) & (Instance.deleted_at.is_(None)),
        ).where(
            WorkspaceAgent.workspace_id == workspace_id,
            WorkspaceAgent.instance_id == instance_id,
            WorkspaceAgent.deleted_at.is_(None),
        )
    )
    row = result.one_or_none()
    if row is None:
        return False
    wa, inst = row

    await _broadcast_leave_message(workspace_id, _agent_for_broadcast(inst, wa))


    await _remove_channel_plugin(inst, db, workspace_id)
    wa.soft_delete()
    await node_card_service.soft_delete_node_card(
        db, node_id=instance_id, workspace_id=workspace_id,
    )
    await db.flush()

    # 移除的是负责人（TL）时顺延给剩余最早加入的成员，避免群组失去 TL。
    ws_result = await db.execute(
        select(Workspace).where(
            Workspace.id == workspace_id, Workspace.deleted_at.is_(None),
        )
    )
    ws = ws_result.scalar_one_or_none()
    if ws is not None and ws.coordinator_instance_id == instance_id:
        ws.coordinator_instance_id = await resolve_default_reply_target(db, workspace_id)

    from app.services import conversation_service
    await conversation_service.sync_conversations_and_notify_topology(workspace_id, db)
    await db.commit()
    return True


async def update_agent(
    db: AsyncSession, workspace_id: str, instance_id: str, data: UpdateAgentRequest,
) -> AgentBrief | None:
    result = await db.execute(
        select(WorkspaceAgent, Instance).join(
            Instance,
            (Instance.id == WorkspaceAgent.instance_id) & (Instance.deleted_at.is_(None)),
        ).where(
            WorkspaceAgent.workspace_id == workspace_id,
            WorkspaceAgent.instance_id == instance_id,
            WorkspaceAgent.deleted_at.is_(None),
        )
    )
    row = result.one_or_none()
    if row is None:
        return None
    wa, inst = row

    old_display_name = wa.display_name
    display_name_changed = False
    if data.display_name is not None:
        wa.display_name = data.display_name or None
        display_name_changed = wa.display_name != old_display_name
    if data.label is not None:
        wa.label = data.label or None
    if data.theme_color is not None:
        wa.theme_color = data.theme_color

    # 同步卡片的展示名。
    if data.display_name is not None:
        card = await node_card_service.get_node_card(
            db, node_id=inst.id, workspace_id=workspace_id,
        )
        if card:
            await node_card_service.update_node_card(
                db, card, name=wa.display_name or inst.name,
            )

    await db.commit()

    if display_name_changed:
        from app.services import conversation_service
        await conversation_service.sync_conversations_and_notify_topology(workspace_id, db)
        await db.commit()

    await db.refresh(wa)
    await db.refresh(inst)
    return _agent_brief(inst, wa)


# ── Channel Plugin Deploy ────────────────────────────

async def _deploy_channel_plugin(inst: Instance, db: AsyncSession, workspace_id: str) -> None:
    """Deploy staffos channel plugin config + restart instance + connect SSE."""
    from app.services.runtime.registries.runtime_registry import spec_of

    # runtime 为空是存量数据，一直按 openclaw 处理
    if inst.runtime and not spec_of(inst.runtime).supports_channel_plugins:
        logger.info(
            "跳过 staffos channel plugin 部署（runtime=%s 无渠道插件）: instance=%s",
            inst.runtime, inst.name,
        )
        return

    try:
        from app.services.llm_config_service import deploy_staffos_channel_plugin
        await deploy_staffos_channel_plugin(inst, db, workspace_id)
    except Exception as e:
        logger.error("部署 channel plugin 失败（非致命）: instance=%s error=%s", inst.name, e)
        return

    try:
        from app.services.llm_config_service import deploy_learning_channel_plugin
        await deploy_learning_channel_plugin(inst, db)
    except Exception as e:
        logger.warning("部署 learning plugin 失败（非致命）: instance=%s error=%s", inst.name, e)

    try:
        from app.services.llm_config_service import deploy_dingtalk_channel_plugin
        await deploy_dingtalk_channel_plugin(inst, db)
    except Exception as e:
        logger.warning("部署 dingtalk plugin 失败（非致命）: instance=%s error=%s", inst.name, e)

    try:
        from app.services.instance_service import restart_instance
        await restart_instance(inst.id, db)
        logger.info("已重启实例以加载 channel plugin: %s", inst.name)
    except Exception as e:
        logger.warning("重启实例失败（非致命）: instance=%s error=%s", inst.name, e)



async def _remove_channel_plugin(inst: Instance, db: AsyncSession, workspace_id: str) -> None:
    """Remove channel plugin config for this workspace (or full cleanup if last)."""
    remaining = await db.execute(
        select(func.count()).select_from(WorkspaceAgent).where(
            WorkspaceAgent.instance_id == inst.id,
            WorkspaceAgent.workspace_id != workspace_id,
            WorkspaceAgent.deleted_at.is_(None),
        )
    )
    remaining_count = remaining.scalar() or 0

    if remaining_count == 0:
        try:
            from app.services.llm_config_service import remove_staffos_channel_plugin
            await remove_staffos_channel_plugin(inst, db)
        except Exception as e:
            logger.error("移除 channel plugin 失败（非致命）: instance=%s error=%s", inst.name, e)
    else:
        try:
            from app.services.llm_config_service import remove_workspace_channel_account
            await remove_workspace_channel_account(inst, db, workspace_id)
        except Exception as e:
            logger.error(
                "移除工作区 channel 账户失败（非致命）: instance=%s workspace=%s error=%s",
                inst.name, workspace_id, e,
            )


_NODE_TYPE_LABELS = {
    "blackboard": "黑板",
    "corridor": "卡片",
    "agent": "AI 员工",
    "human": "成员",
}


async def _notify_topology_status(
    workspace_id: str, inst: Instance, connected: list,
) -> None:
    """广播卡片更新提示。"""
    from datetime import datetime, timezone

    from app.api.workspaces import broadcast_event

    agent_name = inst.agent_display_name or inst.name

    if connected:
        names = []
        for node in connected:
            label = _NODE_TYPE_LABELS.get(node.node_type, node.node_type)
            if node.display_name:
                names.append(f"{node.display_name}({label})")
            else:
                names.append(label)
        content = f"{agent_name} 已自动连接到: {', '.join(names)}。"
    else:
        content = (
            f"{agent_name} 的卡片已更新。"
        )

    broadcast_event(workspace_id, "system:info", {
        "id": f"sys-topo-{inst.id[:8]}-{int(datetime.now(timezone.utc).timestamp())}",
        "sender_type": "system",
        "sender_id": "system",
        "sender_name": "System",
        "content": content,
        "message_type": "system",
        "created_at": datetime.now(timezone.utc).isoformat(),
    })


async def _broadcast_join_message(workspace_id: str, inst: Instance) -> None:
    """Record and broadcast the 'joined workspace' system message immediately."""
    from app.api.workspaces import broadcast_event
    from app.core.deps import async_session_factory
    from app.services import workspace_message_service as msg_service

    agent_name = inst.agent_display_name or inst.name

    try:
        async with async_session_factory() as db:
            from app.services import conversation_service

            blackboard_conv = await conversation_service.get_blackboard_conversation(workspace_id, db)
            conversation_id = blackboard_conv.id if blackboard_conv else None
            msg = await msg_service.record_message(
                db,
                workspace_id=workspace_id,
                sender_type="system",
                sender_id="system",
                sender_name="System",
                content=f"{agent_name} 已加入办公室",
                message_type="system",
                conversation_id=conversation_id,
            )

        broadcast_event(workspace_id, "system:welcome", {
            "id": msg.id,
            "agent_name": agent_name,
            "instance_id": inst.id,
            "content": f"{agent_name} 已加入办公室",
            "sender_type": msg.sender_type,
            "sender_id": msg.sender_id,
            "sender_name": msg.sender_name,
            "message_type": msg.message_type,
            "conversation_id": msg.conversation_id,
            "created_at": msg.created_at.isoformat() if msg.created_at else None,
        })
    except Exception as e:
        logger.warning("广播加入消息失败（非致命）: instance=%s error=%s", inst.name, e)


async def _broadcast_leave_message(workspace_id: str, inst: Instance) -> None:
    """Record and broadcast the 'left workspace' system message before cleanup."""
    from app.api.workspaces import broadcast_event
    from app.core.deps import async_session_factory
    from app.services import workspace_message_service as msg_service

    agent_name = inst.agent_display_name or inst.name
    content = f"{agent_name} 已退出办公室"

    try:
        async with async_session_factory() as db:
            from app.services import conversation_service

            blackboard_conv = await conversation_service.get_blackboard_conversation(workspace_id, db)
            conversation_id = blackboard_conv.id if blackboard_conv else None
            msg = await msg_service.record_message(
                db,
                workspace_id=workspace_id,
                sender_type="system",
                sender_id="system",
                sender_name="System",
                content=content,
                message_type="system",
                conversation_id=conversation_id,
            )

        broadcast_event(workspace_id, "system:info", {
            "id": msg.id,
            "sender_type": msg.sender_type,
            "sender_id": msg.sender_id,
            "sender_name": msg.sender_name,
            "content": content,
            "message_type": msg.message_type,
            "conversation_id": msg.conversation_id,
            "created_at": msg.created_at.isoformat() if msg.created_at else None,
        })
    except Exception as e:
        logger.warning("广播退出消息失败（非致命）: instance=%s error=%s", inst.name, e)


# ── Blackboard ───────────────────────────────────────

def _parse_acceptance(raw: str | None) -> list[AcceptanceItem]:
    """反序列化验收标准。

    这一列是 agent 写进来的自由文本，脏数据（非 JSON、非数组、缺 text）不该让
    整个任务查询炸掉——解析失败一律降级成空清单。
    """
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(items, list):
        return []
    out: list[AcceptanceItem] = []
    for it in items:
        if isinstance(it, str):
            out.append(AcceptanceItem(text=it[:500]))
        elif isinstance(it, dict) and it.get("text"):
            judged_by = it.get("judged_by")
            out.append(AcceptanceItem(
                text=str(it["text"])[:500], done=bool(it.get("done")),
                judged_by=str(judged_by)[:32] if judged_by else None,
                reason=str(it.get("reason") or "")[:500],
            ))
    return out


def _dump_acceptance(items: list[AcceptanceItem] | None) -> str | None:
    if items is None:
        return None
    return json.dumps([i.model_dump() for i in items], ensure_ascii=False)


_CHANGE_NOISE_FIELDS = frozenset({"updated_at", "created_at", "deleted_at"})


def _dirty_field_names(obj) -> list[str]:
    """待提交的脏字段名。

    必须在 commit 前调用——commit 之后 ORM 的属性历史就清空了。
    """
    from sqlalchemy import inspect as sa_inspect

    return sorted(
        attr.key
        for attr in sa_inspect(obj).attrs
        if attr.key not in _CHANGE_NOISE_FIELDS and attr.history.has_changes()
    )


async def _next_task_seq(db: AsyncSession, workspace_id: str) -> int:
    """工作区内的下一个展示序号。

    max+1 而非数据库序列：软删除的行仍占号（与本项目软删除语义一致），
    并发下可能撞号——seq 只做展示不做唯一键，撞了不影响正确性。
    """
    current = (await db.execute(
        select(func.max(WorkspaceTask.seq)).where(
            WorkspaceTask.workspace_id == workspace_id,
        )
    )).scalar()
    return int(current or 0) + 1


def _task_to_info(
    t: WorkspaceTask,
    assignee_name: str | None = None,
    *,
    column_status: str | None = None,
) -> TaskInfo:
    if t.status == "archived":
        status = column_status or "done"
    else:
        status = t.status
    completed_at = t.completed_at or (t.archived_at if t.status == "archived" else None)
    return TaskInfo(
        id=t.id, workspace_id=t.workspace_id, title=t.title,
        description=t.description, status=status, priority=t.priority,
        assignee_instance_id=t.assignee_instance_id, assignee_name=assignee_name,
        created_by_instance_id=t.created_by_instance_id,
        estimated_value=t.estimated_value, actual_value=t.actual_value,
        token_cost=t.token_cost, blocker_reason=t.blocker_reason,
        completed_at=completed_at, archived_at=t.archived_at,
        started_at=t.started_at,
        schedule_id=t.schedule_id, deadline=t.deadline,
        failure_reason=t.failure_reason,
        seq=t.seq, session_id=t.session_id, run_id=t.run_id,
        acceptance_criteria=_parse_acceptance(t.acceptance_criteria),
        origin=t.origin or "agent",
        created_at=t.created_at, updated_at=t.updated_at,
    )


def task_to_brief(info: TaskInfo) -> TaskBrief:
    """TaskInfo -> 事件/信封用的精简投影。"""
    return TaskBrief(
        id=info.id, seq=info.seq, title=info.title, status=info.status,
        priority=info.priority, assignee_instance_id=info.assignee_instance_id,
    )

CONSECUTIVE_FAILURE_THRESHOLD = 3


async def update_schedule_failure_count(
    db: AsyncSession, schedule_id: str | None, *, success: bool, workspace_id: str,
) -> None:
    """Update schedule consecutive_failures / last_succeeded_at.

    Does NOT commit — caller controls the transaction boundary.
    """
    if not schedule_id:
        return
    schedule = await db.get(WorkspaceSchedule, schedule_id)
    if schedule is None or schedule.deleted_at is not None:
        return

    if success:
        schedule.consecutive_failures = 0
        from datetime import datetime, timezone as _tz
        schedule.last_succeeded_at = datetime.now(_tz.utc)
    else:
        old = schedule.consecutive_failures
        schedule.consecutive_failures = old + 1
        new = schedule.consecutive_failures
        if (old < CONSECUTIVE_FAILURE_THRESHOLD <= new) or (
            new >= CONSECUTIVE_FAILURE_THRESHOLD and new % CONSECUTIVE_FAILURE_THRESHOLD == 0
        ):
            from app.api.workspaces import broadcast_event
            broadcast_event(workspace_id, "schedule:consecutive_failures", {
                "schedule_id": schedule.id,
                "name": schedule.name,
                "consecutive_failures": new,
            })


def _obj_to_info(o: WorkspaceObjective, children: list[ObjectiveInfo] | None = None) -> ObjectiveInfo:
    return ObjectiveInfo(
        id=o.id, workspace_id=o.workspace_id, title=o.title,
        description=o.description, progress=o.progress,
        obj_type=o.obj_type, parent_id=o.parent_id,
        children=children or [],
        created_by=o.created_by,
        created_at=o.created_at, updated_at=o.updated_at,
    )


async def get_blackboard(db: AsyncSession, workspace_id: str) -> BlackboardInfo | None:
    result = await db.execute(
        select(Blackboard).where(
            Blackboard.workspace_id == workspace_id,
            Blackboard.deleted_at.is_(None),
        )
    )
    bb = result.scalar_one_or_none()
    if bb is None:
        return None

    task_rows = (await db.execute(
        select(WorkspaceTask).where(
            WorkspaceTask.workspace_id == workspace_id,
            WorkspaceTask.deleted_at.is_(None),
        ).order_by(WorkspaceTask.created_at.desc())
    )).scalars().all()

    instance_ids = {t.assignee_instance_id for t in task_rows if t.assignee_instance_id}
    assignee_map: dict[str, str] = {}
    if instance_ids:
        insts = (await db.execute(
            select(Instance.id, Instance.name).where(
                Instance.id.in_(instance_ids),
                Instance.deleted_at.is_(None),
            )
        )).all()
        assignee_map = {r.id: r.name for r in insts}

    tasks = [_task_to_info(t, assignee_map.get(t.assignee_instance_id)) for t in task_rows]

    obj_rows = (await db.execute(
        select(WorkspaceObjective).where(
            WorkspaceObjective.workspace_id == workspace_id,
            WorkspaceObjective.deleted_at.is_(None),
        ).order_by(WorkspaceObjective.created_at.desc())
    )).scalars().all()
    objectives = [_obj_to_info(o) for o in obj_rows]

    return BlackboardInfo(
        id=bb.id, workspace_id=bb.workspace_id,
        content=bb.content, tasks=tasks, objectives=objectives,
        updated_at=bb.updated_at,
    )


async def update_blackboard(db: AsyncSession, workspace_id: str, data: BlackboardUpdate) -> BlackboardInfo | None:
    result = await db.execute(
        select(Blackboard).where(
            Blackboard.workspace_id == workspace_id,
            Blackboard.deleted_at.is_(None),
        )
    )
    bb = result.scalar_one_or_none()
    if bb is None:
        return None
    bb.content = data.content
    await db.commit()
    await db.refresh(bb)
    return BlackboardInfo(
        id=bb.id, workspace_id=bb.workspace_id,
        content=bb.content, tasks=[], objectives=[],
        updated_at=bb.updated_at,
    )


def _patch_section(markdown: str, section: str, new_content: str) -> str:
    """Replace content under ``## {section}``, or append if not found."""
    lines = markdown.split("\n")
    heading = f"## {section}"
    start = end = -1
    for i, line in enumerate(lines):
        if line.strip() == heading:
            start = i + 1
        elif start >= 0 and line.startswith("## "):
            end = i
            break
    if start >= 0:
        if end < 0:
            end = len(lines)
        lines[start:end] = ["", new_content, ""]
    else:
        lines.extend(["", heading, "", new_content])
    return "\n".join(lines)


async def patch_blackboard_section(
    db: AsyncSession, workspace_id: str, data: BlackboardSectionPatch,
) -> BlackboardInfo | None:
    result = await db.execute(
        select(Blackboard).where(
            Blackboard.workspace_id == workspace_id,
            Blackboard.deleted_at.is_(None),
        )
    )
    bb = result.scalar_one_or_none()
    if bb is None:
        return None
    bb.content = _patch_section(bb.content, data.section, data.content)
    await db.commit()
    await db.refresh(bb)
    return BlackboardInfo(
        id=bb.id, workspace_id=bb.workspace_id,
        content=bb.content, tasks=[], objectives=[],
        updated_at=bb.updated_at,
    )


# ── Tasks ────────────────────────────────────────────

VALID_TASK_STATUSES = {"pending", "in_progress", "done", "blocked", "failed"}
VALID_TASK_PRIORITIES = {"low", "medium", "high", "urgent"}
VALID_TASK_BUCKETS = {"active", "inactive", "column"}
VALID_TASK_ORIGINS = {"agent", "human", "schedule"}


async def _build_task_assignee_map(
    db: AsyncSession,
    rows: Sequence[WorkspaceTask],
) -> dict[str, str]:
    instance_ids = {t.assignee_instance_id for t in rows if t.assignee_instance_id}
    if not instance_ids:
        return {}

    insts = (await db.execute(
        select(Instance.id, Instance.name).where(
            Instance.id.in_(instance_ids),
            Instance.deleted_at.is_(None),
        )
    )).all()
    return {r.id: r.name for r in insts}


def _task_order_by(
    bucket: Literal["active", "inactive", "column"],
    status: str | None,
):
    if bucket == "column":
        return (
            case((WorkspaceTask.status != "archived", 0), else_=1).asc(),
            case(
                (WorkspaceTask.status == "done", func.coalesce(WorkspaceTask.completed_at, WorkspaceTask.updated_at)),
                (WorkspaceTask.status == "archived", func.coalesce(WorkspaceTask.archived_at, WorkspaceTask.updated_at)),
                else_=WorkspaceTask.created_at,
            ).desc(),
            WorkspaceTask.updated_at.desc(),
            WorkspaceTask.created_at.desc(),
        )
    if bucket == "inactive":
        return (
            func.coalesce(WorkspaceTask.archived_at, WorkspaceTask.updated_at).desc(),
            WorkspaceTask.updated_at.desc(),
            WorkspaceTask.created_at.desc(),
        )
    if status == "done":
        return (
            func.coalesce(WorkspaceTask.completed_at, WorkspaceTask.updated_at).desc(),
            WorkspaceTask.updated_at.desc(),
            WorkspaceTask.created_at.desc(),
        )
    return (
        WorkspaceTask.created_at.desc(),
        WorkspaceTask.updated_at.desc(),
    )


async def list_tasks(
    db: AsyncSession, workspace_id: str,
    status: str | None = None, exclude_archived: bool = True,
    session_id: str | None = None,
) -> list[TaskInfo]:
    q = select(WorkspaceTask).where(
        WorkspaceTask.workspace_id == workspace_id,
        WorkspaceTask.deleted_at.is_(None),
    )
    if session_id:
        q = q.where(WorkspaceTask.session_id == session_id)
    if status == "done":
        # 归档语义移除前留下的历史行是 status='archived' + archived_from_status='done'，
        # 在看板上仍归「已完成」列。这里是特意把它们放宽进来的，下面的 exclude_archived
        # 不能再把它们滤掉，否则整个分支等于没写。
        q = q.where(
            or_(
                WorkspaceTask.status == "done",
                and_(
                    WorkspaceTask.status == "archived",
                    WorkspaceTask.archived_from_status == "done",
                ),
            )
        )
    else:
        if status:
            q = q.where(WorkspaceTask.status == status)
        if exclude_archived:
            q = q.where(WorkspaceTask.status != "archived")
    q = q.order_by(WorkspaceTask.created_at.desc())
    rows = (await db.execute(q)).scalars().all()

    assignee_map = await _build_task_assignee_map(db, rows)

    return [_task_to_info(t, assignee_map.get(t.assignee_instance_id)) for t in rows]


async def get_task(
    db: AsyncSession, workspace_id: str, task_id: str,
) -> TaskInfo | None:
    """按 id 取单个任务全量。对话内的任务卡片展开时用它补齐验收标准等字段。"""
    task = (await db.execute(
        select(WorkspaceTask).where(
            WorkspaceTask.id == task_id,
            WorkspaceTask.workspace_id == workspace_id,
            WorkspaceTask.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if task is None:
        return None
    assignee_map = await _build_task_assignee_map(db, [task])
    return _task_to_info(task, assignee_map.get(task.assignee_instance_id))


async def list_tasks_paginated(
    db: AsyncSession,
    workspace_id: str,
    status: str | None = None,
    bucket: Literal["active", "inactive", "column"] = "active",
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[TaskInfo], int]:
    if bucket not in VALID_TASK_BUCKETS:
        return [], 0

    column_status: str | None = None

    if bucket == "inactive":
        if status not in {None, "done", "archived"}:
            return [], 0
        filters = [
            WorkspaceTask.workspace_id == workspace_id,
            WorkspaceTask.deleted_at.is_(None),
            WorkspaceTask.status == "archived",
        ]
    elif bucket == "column":
        if status is None or status not in VALID_TASK_STATUSES:
            return [], 0
        column_status = status
        filters = [
            WorkspaceTask.workspace_id == workspace_id,
            WorkspaceTask.deleted_at.is_(None),
            or_(
                WorkspaceTask.status == status,
                and_(
                    WorkspaceTask.status == "archived",
                    WorkspaceTask.archived_from_status == status,
                ),
            ),
        ]
    else:
        filters = [
            WorkspaceTask.workspace_id == workspace_id,
            WorkspaceTask.deleted_at.is_(None),
        ]
        if status == "archived":
            return [], 0
        if status is not None:
            if status not in VALID_TASK_STATUSES:
                return [], 0
            filters.append(WorkspaceTask.status == status)
        else:
            filters.append(WorkspaceTask.status.in_(tuple(sorted(VALID_TASK_STATUSES))))

    total = int((await db.execute(
        select(func.count()).select_from(WorkspaceTask).where(*filters)
    )).scalar_one())

    q = (
        select(WorkspaceTask)
        .where(*filters)
        .order_by(*_task_order_by(bucket, status))
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = (await db.execute(q)).scalars().all()
    assignee_map = await _build_task_assignee_map(db, rows)
    return [
        _task_to_info(t, assignee_map.get(t.assignee_instance_id), column_status=column_status)
        for t in rows
    ], total


async def _resolve_assignee_id(
    db: AsyncSession, workspace_id: str, raw_id: str | None,
) -> str | None:
    """Resolve assignee_id that may be a display name into an instance UUID."""
    if not raw_id:
        return None
    from app.services.collaboration_service import find_agent_by_name_or_id, looks_like_uuid
    if looks_like_uuid(raw_id):
        return raw_id
    inst = await find_agent_by_name_or_id(db, workspace_id, raw_id)
    return inst.id if inst else None


async def create_task(
    db: AsyncSession, workspace_id: str, data: TaskCreate,
    created_by_instance_id: str | None = None,
    schedule_id: str | None = None,
    deadline: datetime | None = None,
) -> TaskInfo:
    resolved_assignee = await _resolve_assignee_id(db, workspace_id, data.assignee_id)
    task = WorkspaceTask(
        workspace_id=workspace_id,
        title=data.title,
        description=data.description,
        priority=data.priority if data.priority in VALID_TASK_PRIORITIES else "medium",
        assignee_instance_id=resolved_assignee,
        created_by_instance_id=created_by_instance_id,
        estimated_value=data.estimated_value,
        schedule_id=schedule_id,
        deadline=deadline,
        seq=await _next_task_seq(db, workspace_id),
        session_id=data.session_id,
        run_id=data.run_id,
        acceptance_criteria=_dump_acceptance(
            None if data.acceptance_criteria is None
            # 建任务时同样不接受送来的 done 与判定留痕，理由见 _settle_acceptance_verdicts
            else _settle_acceptance_verdicts(None, data.acceptance_criteria)
        ),
        origin=data.origin if data.origin in VALID_TASK_ORIGINS else "agent",
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)

    assignee_name = None
    if task.assignee_instance_id:
        inst = (await db.execute(
            select(Instance.name).where(
                Instance.id == task.assignee_instance_id,
                Instance.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        assignee_name = inst
    return _task_to_info(task, assignee_name)


def _settle_acceptance_verdicts(
    stored: str | None, incoming: list[AcceptanceItem],
) -> list[AcceptanceItem]:
    """把接口送来的验收标准跟库里的判定对齐。

    两条规矩：

    - **智能体改不了 `done`**（P2-B-2）。条目文本随它改（拆条、改措辞都是正常的），
      但打不打勾不归它管——判定权在 ``task_acceptance`` 的独立 grader 手里。人工
      不受限制：把某条打回去是人的决定。新增的条目库里没有对应文本，按未完成落地。
    - **`judged_by` / `reason` 谁都写不进来**（P2-B-3）。这两个字段只由
      ``task_acceptance`` 直接写库列；这里一律按库里的现值带回去，人工改动了 `done`
      的条目则清空——人工改判之后还挂着 grader 的旧理由，比没有理由更误导。
    """
    from app.core.security import get_auth_actor

    actor = get_auth_actor()
    is_agent = actor is not None and actor.actor_type == "agent"
    prior = {i.text: i for i in _parse_acceptance(stored)}

    out: list[AcceptanceItem] = []
    for item in incoming:
        old = prior.get(item.text)
        done = (old is not None and old.done) if is_agent else item.done
        keeps_verdict = old is not None and old.done == done
        out.append(AcceptanceItem(
            text=item.text, done=done,
            judged_by=old.judged_by if keeps_verdict else None,
            reason=old.reason if keeps_verdict else "",
        ))
    return out


async def update_task(
    db: AsyncSession, workspace_id: str, task_id: str, data: TaskUpdate,
) -> tuple[TaskInfo, bool, str, str, list[str]] | None:
    """更新任务。

    返回 (任务, 状态是否变化, 旧状态, 新状态, 变更字段名)；任务不存在返回 None。
    """
    from datetime import datetime, timezone as tz

    result = await db.execute(
        select(WorkspaceTask).where(
            WorkspaceTask.id == task_id,
            WorkspaceTask.workspace_id == workspace_id,
            WorkspaceTask.deleted_at.is_(None),
        )
    )
    task = result.scalar_one_or_none()
    if task is None:
        return None

    old_status = task.status

    if data.title is not None:
        task.title = data.title
    if data.description is not None:
        task.description = data.description
    normalized_status = "done" if data.status == "archived" else data.status
    if normalized_status is not None and normalized_status in VALID_TASK_STATUSES:
        task.status = normalized_status
        if normalized_status == "in_progress" and task.started_at is None:
            task.started_at = datetime.now(tz.utc)
        if normalized_status == "done" and task.completed_at is None:
            task.completed_at = datetime.now(tz.utc)
        if normalized_status != "done":
            task.archived_at = None
    if data.priority is not None and data.priority in VALID_TASK_PRIORITIES:
        task.priority = data.priority
    if data.assignee_id is not None:
        task.assignee_instance_id = await _resolve_assignee_id(
            db, workspace_id, data.assignee_id,
        ) or data.assignee_id
    if data.estimated_value is not None:
        task.estimated_value = data.estimated_value
    if data.actual_value is not None:
        task.actual_value = data.actual_value
    if data.token_cost is not None:
        task.token_cost = data.token_cost
    if data.blocker_reason is not None:
        task.blocker_reason = data.blocker_reason
    if data.acceptance_criteria is not None:
        task.acceptance_criteria = _dump_acceptance(
            _settle_acceptance_verdicts(task.acceptance_criteria, data.acceptance_criteria),
        )
    if normalized_status == "failed" and task.schedule_id and not task.failure_reason:
        from app.models.workspace_task import FAILURE_AGENT_REPORTED
        task.failure_reason = FAILURE_AGENT_REPORTED

    # 变更字段清单，驱动前端卡片的 "Updated" 徽章。用 ORM 的脏字段历史统一算，
    # 而不是逐字段手写比较——后者每加一个字段就会漏一处。必须在 commit 前取，
    # commit 后 history 就清空了。
    changed = _dirty_field_names(task)

    await db.commit()
    await db.refresh(task)

    assignee_name = None
    if task.assignee_instance_id:
        inst = (await db.execute(
            select(Instance.name).where(
                Instance.id == task.assignee_instance_id,
                Instance.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        assignee_name = inst

    new_status = task.status
    status_changed = old_status != new_status

    info = _task_to_info(task, assignee_name)
    return info, status_changed, old_status, new_status, changed


async def archive_task(db: AsyncSession, workspace_id: str, task_id: str) -> TaskInfo | None:
    from datetime import datetime, timezone as tz

    result = await db.execute(
        select(WorkspaceTask).where(
            WorkspaceTask.id == task_id,
            WorkspaceTask.workspace_id == workspace_id,
            WorkspaceTask.deleted_at.is_(None),
        )
    )
    task = result.scalar_one_or_none()
    if task is None:
        return None

    # 重复归档保持幂等：不覆盖首次归档记下的原状态与时间。
    if task.status != "archived":
        task.archived_from_status = task.status
        task.status = "archived"
        task.archived_at = datetime.now(tz.utc)
        await db.commit()
        await db.refresh(task)

    assignee_name = None
    if task.assignee_instance_id:
        assignee_name = (await db.execute(
            select(Instance.name).where(
                Instance.id == task.assignee_instance_id,
                Instance.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
    return _task_to_info(task, assignee_name)


# ── Objectives ───────────────────────────────────────

async def list_objectives(db: AsyncSession, workspace_id: str, flat: bool = False) -> list[ObjectiveInfo]:
    rows = (await db.execute(
        select(WorkspaceObjective).where(
            WorkspaceObjective.workspace_id == workspace_id,
            WorkspaceObjective.deleted_at.is_(None),
        ).order_by(WorkspaceObjective.created_at.desc())
    )).scalars().all()

    if flat:
        return [_obj_to_info(o) for o in rows]

    by_parent: dict[str | None, list[WorkspaceObjective]] = {}
    for o in rows:
        by_parent.setdefault(o.parent_id, []).append(o)

    def _build(parent_key: str | None) -> list[ObjectiveInfo]:
        items = by_parent.get(parent_key, [])
        result = []
        for o in items:
            child_infos = _build(o.id)
            result.append(_obj_to_info(o, children=child_infos))
        return result

    return _build(None)


async def create_objective(
    db: AsyncSession, workspace_id: str, data: ObjectiveCreate, user_id: str | None = None,
) -> ObjectiveInfo:
    obj = WorkspaceObjective(
        workspace_id=workspace_id,
        title=data.title,
        description=data.description,
        obj_type=data.obj_type,
        parent_id=data.parent_id,
        created_by=user_id,
    )
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return _obj_to_info(obj)


async def update_objective(
    db: AsyncSession, workspace_id: str, objective_id: str, data: ObjectiveUpdate,
) -> ObjectiveInfo | None:
    result = await db.execute(
        select(WorkspaceObjective).where(
            WorkspaceObjective.id == objective_id,
            WorkspaceObjective.workspace_id == workspace_id,
            WorkspaceObjective.deleted_at.is_(None),
        )
    )
    obj = result.scalar_one_or_none()
    if obj is None:
        return None
    if data.title is not None:
        obj.title = data.title
    if data.description is not None:
        obj.description = data.description
    if data.progress is not None:
        obj.progress = max(0.0, min(1.0, data.progress))
    if data.obj_type is not None:
        obj.obj_type = data.obj_type
    if data.parent_id is not None:
        obj.parent_id = data.parent_id
    await db.commit()
    await db.refresh(obj)
    return _obj_to_info(obj)


# ── Workspace Members ────────────────────────────────

async def list_workspace_members(db: AsyncSession, workspace_id: str) -> list[WorkspaceMemberInfo]:
    from app.models.user import User
    result = await db.execute(
        select(WorkspaceMember, User).join(User, WorkspaceMember.user_id == User.id).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.deleted_at.is_(None),
            User.deleted_at.is_(None),
        )
    )
    members = []
    for wm, user in result.all():
        members.append(WorkspaceMemberInfo(
            user_id=user.id, user_name=user.name,
            user_email=user.email, user_avatar_url=user.avatar_url,
            role=wm.role, is_admin=wm.is_admin,
            permissions=wm.permissions or [],
            created_at=wm.created_at,
        ))
    return members


async def add_workspace_member(
    db: AsyncSession,
    workspace_id: str,
    user_id: str,
    permissions: list[str] | None = None,
    is_admin: bool = False,
) -> WorkspaceMemberInfo:
    from app.models.user import User
    from app.models.workspace_member import WORKSPACE_PERMISSIONS

    existing = await db.execute(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
            WorkspaceMember.deleted_at.is_(None),
        )
    )
    if existing.scalar_one_or_none():
        raise ValueError("用户已是办公室成员")

    perms = [p for p in (permissions or []) if p in WORKSPACE_PERMISSIONS]
    wm = WorkspaceMember(
        workspace_id=workspace_id,
        user_id=user_id,
        role="editor",
        is_admin=is_admin,
        permissions=perms,
    )
    db.add(wm)
    await db.commit()

    user_result = await db.execute(
        select(User).where(User.id == user_id, User.deleted_at.is_(None))
    )
    user = user_result.scalar_one()
    return WorkspaceMemberInfo(
        user_id=user.id, user_name=user.name,
        user_email=user.email, user_avatar_url=user.avatar_url,
        role=wm.role, is_admin=wm.is_admin,
        permissions=wm.permissions or [],
        created_at=wm.created_at,
    )


async def update_workspace_member_permissions(
    db: AsyncSession,
    workspace_id: str,
    user_id: str,
    permissions: list[str] | None = None,
    is_admin: bool | None = None,
) -> bool:
    from app.models.workspace_member import WORKSPACE_PERMISSIONS

    result = await db.execute(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
            WorkspaceMember.deleted_at.is_(None),
        )
    )
    wm = result.scalar_one_or_none()
    if wm is None:
        return False
    if permissions is not None:
        wm.permissions = [p for p in permissions if p in WORKSPACE_PERMISSIONS]
    if is_admin is not None:
        wm.is_admin = is_admin
    await db.commit()
    return True


async def remove_workspace_member(
    db: AsyncSession, workspace_id: str, user_id: str, operator_name: str = "",
) -> bool:
    result = await db.execute(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
            WorkspaceMember.deleted_at.is_(None),
        )
    )
    wm = result.scalar_one_or_none()
    if wm is None:
        return False

    human_hexes = []

    if human_hexes and operator_name:
        try:
            from app.services.collaboration_service import deliver_to_human
            await deliver_to_human(
                workspace_id=workspace_id,
                human_hex_id=human_hexes[0].id,
                source_name="System",
                message=f"你已被 {operator_name} 移出办公室",
            )
        except Exception as e:
            logger.warning("发送移除通知失败（非致命）: %s", e)

    from app.api.workspaces import broadcast_event
    for hh in human_hexes:
        hh.soft_delete()
        broadcast_event(workspace_id, "human:hex_removed", {"hex_id": hh.id})

    wm.soft_delete()
    await db.commit()
    return True


# ── Blackboard Posts (BBS) ────────────────────────────

MENTION_PATTERN = re.compile(r"@(agent|human):([a-f0-9\-]{36})")


def _parse_mentions(content: str) -> list[MentionInfo]:
    return [
        MentionInfo(type=m.group(1), id=m.group(2))
        for m in MENTION_PATTERN.finditer(content)
    ]


def _reply_to_info(r: BlackboardReply) -> ReplyInfo:
    return ReplyInfo(
        id=r.id,
        post_id=r.post_id,
        floor_number=r.floor_number,
        content=r.content,
        author_type=r.author_type,
        author_id=r.author_id,
        author_name=r.author_name,
        created_at=r.created_at,
    )


def _post_to_info(p: BlackboardPost, *, include_replies: bool = False) -> PostInfo:
    replies = []
    if include_replies and p.replies:
        replies = [
            _reply_to_info(r) for r in p.replies if r.deleted_at is None
        ]
    return PostInfo(
        id=p.id,
        workspace_id=p.workspace_id,
        title=p.title,
        content=p.content,
        author_type=p.author_type,
        author_id=p.author_id,
        author_name=p.author_name,
        is_pinned=p.is_pinned,
        reply_count=p.reply_count,
        replies=replies,
        mentions=_parse_mentions(p.content),
        created_at=p.created_at,
        updated_at=p.updated_at,
        last_reply_at=p.last_reply_at,
    )


def _post_to_list_item(p: BlackboardPost) -> PostListItem:
    return PostListItem(
        id=p.id,
        workspace_id=p.workspace_id,
        title=p.title,
        author_type=p.author_type,
        author_id=p.author_id,
        author_name=p.author_name,
        is_pinned=p.is_pinned,
        reply_count=p.reply_count,
        created_at=p.created_at,
        last_reply_at=p.last_reply_at,
    )


async def list_posts(
    db: AsyncSession,
    workspace_id: str,
    page: int = 1,
    size: int = 20,
) -> tuple[list[PostListItem], int]:
    base = select(BlackboardPost).where(
        BlackboardPost.workspace_id == workspace_id,
        BlackboardPost.deleted_at.is_(None),
    )
    total = (await db.execute(select(func.count()).select_from(base.subquery()))).scalar() or 0

    q = base.order_by(
        BlackboardPost.is_pinned.desc(),
        BlackboardPost.last_reply_at.desc().nullslast(),
        BlackboardPost.created_at.desc(),
    ).offset((page - 1) * size).limit(size)
    rows = (await db.execute(q)).scalars().all()
    return [_post_to_list_item(p) for p in rows], total


async def get_post(
    db: AsyncSession, workspace_id: str, post_id: str,
) -> PostInfo | None:
    result = await db.execute(
        select(BlackboardPost).where(
            BlackboardPost.id == post_id,
            BlackboardPost.workspace_id == workspace_id,
            BlackboardPost.deleted_at.is_(None),
        )
    )
    post = result.scalar_one_or_none()
    if post is None:
        return None
    return _post_to_info(post, include_replies=True)


async def create_post(
    db: AsyncSession,
    workspace_id: str,
    author_type: str,
    author_id: str,
    author_name: str,
    data: PostCreate,
) -> tuple[PostInfo, list[MentionInfo]]:
    post = BlackboardPost(
        workspace_id=workspace_id,
        title=data.title,
        content=data.content,
        author_type=author_type,
        author_id=author_id,
        author_name=author_name,
    )
    db.add(post)
    await db.commit()
    await db.refresh(post)
    mentions = _parse_mentions(data.content)
    return _post_to_info(post), mentions


async def update_post(
    db: AsyncSession,
    workspace_id: str,
    post_id: str,
    author_id: str,
    data: PostUpdate,
) -> PostInfo | None:
    result = await db.execute(
        select(BlackboardPost).where(
            BlackboardPost.id == post_id,
            BlackboardPost.workspace_id == workspace_id,
            BlackboardPost.deleted_at.is_(None),
        )
    )
    post = result.scalar_one_or_none()
    if post is None or post.author_id != author_id:
        return None
    if data.title is not None:
        post.title = data.title
    if data.content is not None:
        post.content = data.content
    await db.commit()
    await db.refresh(post)
    return _post_to_info(post, include_replies=True)


async def delete_post(
    db: AsyncSession, workspace_id: str, post_id: str,
) -> bool:
    result = await db.execute(
        select(BlackboardPost).where(
            BlackboardPost.id == post_id,
            BlackboardPost.workspace_id == workspace_id,
            BlackboardPost.deleted_at.is_(None),
        )
    )
    post = result.scalar_one_or_none()
    if post is None:
        return False
    post.soft_delete()
    await db.commit()
    return True


async def pin_post(
    db: AsyncSession, workspace_id: str, post_id: str, pinned: bool,
) -> PostInfo | None:
    result = await db.execute(
        select(BlackboardPost).where(
            BlackboardPost.id == post_id,
            BlackboardPost.workspace_id == workspace_id,
            BlackboardPost.deleted_at.is_(None),
        )
    )
    post = result.scalar_one_or_none()
    if post is None:
        return None
    post.is_pinned = pinned
    await db.commit()
    await db.refresh(post)
    return _post_to_info(post)


async def create_reply(
    db: AsyncSession,
    post_id: str,
    author_type: str,
    author_id: str,
    author_name: str,
    data: ReplyCreate,
) -> tuple[ReplyInfo, BlackboardPost, list[MentionInfo]] | None:
    result = await db.execute(
        select(BlackboardPost).where(
            BlackboardPost.id == post_id,
            BlackboardPost.deleted_at.is_(None),
        )
    )
    post = result.scalar_one_or_none()
    if post is None:
        return None

    floor_result = await db.execute(
        select(func.max(BlackboardReply.floor_number)).where(
            BlackboardReply.post_id == post_id,
            BlackboardReply.deleted_at.is_(None),
        )
    )
    next_floor_number = (floor_result.scalar_one_or_none() or 0) + 1

    reply = BlackboardReply(
        post_id=post_id,
        floor_number=next_floor_number,
        content=data.content,
        author_type=author_type,
        author_id=author_id,
        author_name=author_name,
    )
    db.add(reply)
    post.reply_count = (post.reply_count or 0) + 1
    post.last_reply_at = func.now()
    await db.commit()
    await db.refresh(reply)
    await db.refresh(post)

    mentions = _parse_mentions(data.content)
    return _reply_to_info(reply), post, mentions


async def mark_post_read(
    db: AsyncSession, post_id: str, reader_type: str, reader_id: str,
) -> None:
    existing = await db.execute(
        select(PostRead).where(
            PostRead.post_id == post_id,
            PostRead.reader_id == reader_id,
            PostRead.deleted_at.is_(None),
        )
    )
    if existing.scalar_one_or_none() is not None:
        return
    db.add(PostRead(post_id=post_id, reader_type=reader_type, reader_id=reader_id))
    await db.commit()


async def get_unread_count(
    db: AsyncSession, workspace_id: str, reader_type: str, reader_id: str,
) -> int:
    total_posts = select(BlackboardPost.id).where(
        BlackboardPost.workspace_id == workspace_id,
        BlackboardPost.deleted_at.is_(None),
    )
    read_posts = select(PostRead.post_id).where(
        PostRead.reader_id == reader_id,
        PostRead.deleted_at.is_(None),
    )
    unread = select(func.count()).select_from(
        total_posts.except_(read_posts).subquery()
    )
    return (await db.execute(unread)).scalar() or 0


# ── Blackboard Shared Files (TOS-backed) ─────────────

def _validate_path(path: str) -> str:
    if not path.startswith("/"):
        path = "/" + path
    if not path.endswith("/"):
        path += "/"
    if ".." in path:
        raise ValueError("Path must not contain '..'")
    return path


def _file_to_info(f: BlackboardFile) -> FileInfo:
    return FileInfo(
        id=f.id,
        workspace_id=f.workspace_id,
        parent_path=f.parent_path,
        name=f.name,
        is_directory=f.is_directory,
        file_size=f.file_size,
        content_type=f.content_type,
        uploader_type=f.uploader_type,
        uploader_id=f.uploader_id,
        uploader_name=f.uploader_name,
        created_at=f.created_at,
        updated_at=f.updated_at,
    )


_DEFAULT_ROOT_DIRS = ["documents", "code", "temp"]


async def _ensure_default_dirs(db: AsyncSession, workspace_id: str) -> None:
    for name in _DEFAULT_ROOT_DIRS:
        existing = (await db.execute(
            select(BlackboardFile.id).where(
                BlackboardFile.workspace_id == workspace_id,
                BlackboardFile.parent_path == "/",
                BlackboardFile.name == name,
                BlackboardFile.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        if existing is None:
            db.add(BlackboardFile(
                workspace_id=workspace_id,
                parent_path="/",
                name=name,
                is_directory=True,
                uploader_type="system",
                uploader_id="system",
                uploader_name="System",
            ))
    await db.commit()


async def list_shared_files(
    db: AsyncSession, workspace_id: str, parent_path: str = "/",
) -> list[FileInfo]:
    parent_path = _validate_path(parent_path)
    rows = (await db.execute(
        select(BlackboardFile).where(
            BlackboardFile.workspace_id == workspace_id,
            BlackboardFile.parent_path == parent_path,
            BlackboardFile.deleted_at.is_(None),
        ).order_by(
            BlackboardFile.is_directory.desc(),
            BlackboardFile.name.asc(),
        )
    )).scalars().all()

    if parent_path == "/" and len(rows) == 0:
        await _ensure_default_dirs(db, workspace_id)
        rows = (await db.execute(
            select(BlackboardFile).where(
                BlackboardFile.workspace_id == workspace_id,
                BlackboardFile.parent_path == "/",
                BlackboardFile.deleted_at.is_(None),
            ).order_by(
                BlackboardFile.is_directory.desc(),
                BlackboardFile.name.asc(),
            )
        )).scalars().all()

    return [_file_to_info(f) for f in rows]


async def create_shared_directory(
    db: AsyncSession,
    workspace_id: str,
    uploader_type: str,
    uploader_id: str,
    uploader_name: str,
    data: MkdirRequest,
) -> FileInfo:
    parent_path = _validate_path(data.parent_path)
    existing = (await db.execute(
        select(BlackboardFile).where(
            BlackboardFile.workspace_id == workspace_id,
            BlackboardFile.parent_path == parent_path,
            BlackboardFile.name == data.name,
            BlackboardFile.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if existing is not None:
        return _file_to_info(existing)
    d = BlackboardFile(
        workspace_id=workspace_id,
        parent_path=parent_path,
        name=data.name,
        is_directory=True,
        uploader_type=uploader_type,
        uploader_id=uploader_id,
        uploader_name=uploader_name,
    )
    db.add(d)
    await db.commit()
    await db.refresh(d)
    return _file_to_info(d)


async def upload_shared_file_bytes(
    db: AsyncSession,
    workspace_id: str,
    uploader_type: str,
    uploader_id: str,
    uploader_name: str,
    *,
    filename: str,
    file_bytes: bytes,
    content_type: str,
    parent_path: str = "/",
) -> FileInfo:
    parent_path = _validate_path(parent_path)
    storage_key = await storage_service.upload_file(
        file_bytes, filename, content_type,
        workspace_id,
    )
    existing = (await db.execute(
        select(BlackboardFile).where(
            BlackboardFile.workspace_id == workspace_id,
            BlackboardFile.parent_path == parent_path,
            BlackboardFile.name == filename,
            BlackboardFile.deleted_at.is_(None),
        )
    )).scalar_one_or_none()

    if existing is not None:
        if existing.storage_key:
            await storage_service.delete_file(existing.storage_key)
        existing.storage_key = storage_key
        existing.file_size = len(file_bytes)
        existing.content_type = content_type
        existing.uploader_type = uploader_type
        existing.uploader_id = uploader_id
        existing.uploader_name = uploader_name
        await db.commit()
        await db.refresh(existing)
        return _file_to_info(existing)

    f = BlackboardFile(
        workspace_id=workspace_id,
        parent_path=parent_path,
        name=filename,
        is_directory=False,
        file_size=len(file_bytes),
        content_type=content_type,
        storage_key=storage_key,
        uploader_type=uploader_type,
        uploader_id=uploader_id,
        uploader_name=uploader_name,
    )
    db.add(f)
    await db.commit()
    await db.refresh(f)
    return _file_to_info(f)


async def upload_shared_file(
    db: AsyncSession,
    workspace_id: str,
    uploader_type: str,
    uploader_id: str,
    uploader_name: str,
    data: FileWriteRequest,
) -> FileInfo:
    try:
        file_bytes = base64.b64decode(data.content, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise BadRequestError(
            "文件内容不是有效的 Base64 编码",
            message_key="errors.file.invalid_base64",
        ) from exc
    return await upload_shared_file_bytes(
        db, workspace_id, uploader_type, uploader_id, uploader_name,
        filename=data.filename, file_bytes=file_bytes,
        content_type=data.content_type, parent_path=data.parent_path,
    )


async def copy_shared_file(
    db: AsyncSession,
    workspace_id: str,
    uploader_type: str,
    uploader_id: str,
    uploader_name: str,
    file_id: str,
    target_parent_path: str,
    target_filename: str | None = None,
) -> FileInfo | None:
    source = (await db.execute(
        select(BlackboardFile).where(
            BlackboardFile.id == file_id,
            BlackboardFile.workspace_id == workspace_id,
            BlackboardFile.is_directory.is_(False),
            BlackboardFile.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if source is None or not source.storage_key:
        return None
    content = await storage_service.download_file(source.storage_key)
    return await upload_shared_file_bytes(
        db, workspace_id, uploader_type, uploader_id, uploader_name,
        filename=target_filename or source.name,
        file_bytes=content,
        content_type=source.content_type,
        parent_path=target_parent_path,
    )


async def get_shared_file_url(
    db: AsyncSession, workspace_id: str, file_id: str,
) -> str | None:
    result = await db.execute(
        select(BlackboardFile).where(
            BlackboardFile.id == file_id,
            BlackboardFile.workspace_id == workspace_id,
            BlackboardFile.is_directory.is_(False),
            BlackboardFile.deleted_at.is_(None),
        )
    )
    f = result.scalar_one_or_none()
    if f is None or not f.storage_key:
        return None
    url = await storage_service.get_presigned_url(f.storage_key)
    # agent 工具会把该 URL 直接写进回复，必须是绝对地址（相对路径会被 LLM 编造域名）
    return storage_service.to_public_url(url)


async def read_shared_file(
    db: AsyncSession, workspace_id: str, file_id: str,
) -> tuple[str, str] | None:
    """Return (base64_content, content_type) for agent tool read_file."""
    result = await db.execute(
        select(BlackboardFile).where(
            BlackboardFile.id == file_id,
            BlackboardFile.workspace_id == workspace_id,
            BlackboardFile.is_directory.is_(False),
            BlackboardFile.deleted_at.is_(None),
        )
    )
    f = result.scalar_one_or_none()
    if f is None or not f.storage_key:
        return None

    content = await storage_service.download_file(f.storage_key)
    return base64.b64encode(content).decode(), f.content_type


async def delete_shared_file(
    db: AsyncSession, workspace_id: str, file_id: str,
) -> bool:
    result = await db.execute(
        select(BlackboardFile).where(
            BlackboardFile.id == file_id,
            BlackboardFile.workspace_id == workspace_id,
            BlackboardFile.deleted_at.is_(None),
        )
    )
    f = result.scalar_one_or_none()
    if f is None:
        return False
    if f.is_directory:
        children = (await db.execute(
            select(BlackboardFile).where(
                BlackboardFile.workspace_id == workspace_id,
                BlackboardFile.parent_path == f.parent_path + f.name + "/",
                BlackboardFile.deleted_at.is_(None),
            )
        )).scalars().all()
        for child in children:
            if child.storage_key:
                await storage_service.delete_file(child.storage_key)
            child.soft_delete()
    else:
        if f.storage_key:
            await storage_service.delete_file(f.storage_key)
    f.soft_delete()
    await db.commit()
    return True


async def restart_all_instances(workspace_id: str, db: AsyncSession) -> dict:
    from app.services import instance_service

    agents_result = await db.execute(
        select(Instance, WorkspaceAgent).join(
            WorkspaceAgent,
            (WorkspaceAgent.instance_id == Instance.id) & (WorkspaceAgent.deleted_at.is_(None)),
        ).where(
            WorkspaceAgent.workspace_id == workspace_id,
            Instance.deleted_at.is_(None),
        )
    )
    agents = agents_result.all()

    restartable = [
        (inst, wa) for inst, wa in agents
        if inst.status in ("running", "learning")
    ]

    if not restartable:
        return {"total": len(agents), "succeeded": 0, "failed": 0, "skipped": len(agents), "details": []}

    details = []
    succeeded = 0
    failed = 0
    for inst, _wa in restartable:
        try:
            await instance_service.restart_instance(inst.id, db)
            succeeded += 1
            details.append({"instance_id": inst.id, "name": inst.name, "status": "ok"})
        except Exception as exc:
            failed += 1
            details.append({"instance_id": inst.id, "name": inst.name, "status": "failed", "error": str(exc)[:200]})
            logger.warning("批量重启: 实例 %s 失败: %s", inst.name, exc)

    return {
        "total": len(agents),
        "succeeded": succeeded,
        "failed": failed,
        "skipped": len(agents) - len(restartable),
        "details": details,
    }
