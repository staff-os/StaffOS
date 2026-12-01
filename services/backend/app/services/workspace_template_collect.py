"""收集保存工作区模板所需的成员配置与卡片数据。"""

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import not_deleted
from app.models.instance import Instance, InstanceStatus
from app.models.instance_mcp_server import InstanceMcpServer
from app.models.skill import InstanceSkill, InstanceSkillStatus, Skill
from app.models.user_llm_config import UserLlmConfig
from app.models.workspace_agent import WorkspaceAgent
from app.services.runtime import node_card as node_card_service

logger = logging.getLogger(__name__)


async def collect_internal_template_payload(
    db: AsyncSession,
    workspace_id: str,
) -> tuple[list[dict], list[dict], dict, list[str]]:
    """
    Returns (agent_specs, human_specs, topology_snapshot, warnings).
    Raises ValueError if no running agents.
    """
    warnings: list[str] = []

    wa_result = await db.execute(
        select(WorkspaceAgent, Instance)
        .join(Instance, WorkspaceAgent.instance_id == Instance.id)
        .where(
            WorkspaceAgent.workspace_id == workspace_id,
            WorkspaceAgent.deleted_at.is_(None),
            Instance.deleted_at.is_(None),
            Instance.status == InstanceStatus.running,
        )
    )
    rows = list(wa_result.all())
    if not rows:
        raise ValueError("工作区至少需要 1 个运行中的 Agent 才能保存为模板")

    # WorkspaceAgent 不再存 hex 坐标（`06c6bc88`），唯一来源是 node_cards。模板里仍要
    # 带坐标：部署时靠它给卡片占位，前端勾选员工也按坐标标识某一格。工作台直接绑进来的
    # 员工没有卡片，顺序补一个没被占用的格子。
    cards = await node_card_service.list_node_cards(
        db, workspace_id=workspace_id, node_type="agent",
    )
    card_pos = {c.node_id: (c.hex_q, c.hex_r) for c in cards}
    used = set(card_pos.values())
    positions: dict[str, tuple[int, int]] = {}
    next_q = 1
    for _wa, inst in rows:
        pos = card_pos.get(inst.id)
        if pos is None:
            while (next_q, 0) in used:
                next_q += 1
            pos = (next_q, 0)
            used.add(pos)
        positions[inst.id] = pos
    rows.sort(key=lambda row: positions[row[1].id])

    agent_specs: list[dict] = []
    for wa, inst in rows:
        skill_rows = await db.execute(
            select(Skill.slug)
            .join(InstanceSkill, InstanceSkill.skill_id == Skill.id)
            .where(
                InstanceSkill.instance_id == inst.id,
                InstanceSkill.status == InstanceSkillStatus.installed,
                InstanceSkill.deleted_at.is_(None),
                not_deleted(Skill),
            )
        )
        skill_slugs = [r[0] for r in skill_rows.all()]

        mcp_result = await db.execute(
            select(InstanceMcpServer).where(
                InstanceMcpServer.instance_id == inst.id,
                InstanceMcpServer.is_active.is_(True),
                InstanceMcpServer.source != "skill",
                not_deleted(InstanceMcpServer),
            )
        )
        mcp_servers: list[dict] = []
        for m in mcp_result.scalars().all():
            mcp_servers.append({
                "name": m.name,
                "transport": m.transport,
                "url": m.url,
                "command": m.command,
                "args": m.args if isinstance(m.args, dict) else (m.args or {}),
                "source": m.source,
            })

        llm_providers = await _llm_providers_snapshot(db, inst)

        agent_specs.append({
            "hex_q": positions[inst.id][0],
            "hex_r": positions[inst.id][1],
            "display_name": wa.display_name or inst.name,
            "label": wa.label,
            "runtime": inst.runtime,
            "compute_provider": inst.compute_provider,
            "resources": {
                "cpu_request": inst.cpu_request,
                "cpu_limit": inst.cpu_limit,
                "mem_request": inst.mem_request,
                "mem_limit": inst.mem_limit,
                "storage_size": inst.storage_size,
                "quota_cpu": inst.quota_cpu,
                "quota_mem": inst.quota_mem,
            },
            "llm_providers": llm_providers,
            "skill_slugs": skill_slugs,
            "mcp_servers": mcp_servers,
        })

        if inst.compute_provider == "docker":
            warnings.append(f"实例「{inst.name}」为 Docker 部署，已纳入模板")

    human_specs: list[dict] = []
    topology_snapshot = {
        "nodes": [],
        "edges": [],
    }

    return agent_specs, human_specs, topology_snapshot, warnings


async def _llm_providers_snapshot(db: AsyncSession, inst: Instance) -> list[dict[str, Any]]:
    raw = inst.llm_providers
    if not raw:
        return []
    providers: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                providers.append(item)
            elif isinstance(item, dict) and item.get("provider"):
                providers.append(str(item["provider"]))
    out: list[dict[str, Any]] = []
    for prov in providers:
        r = await db.execute(
            select(UserLlmConfig).where(
                UserLlmConfig.user_id == inst.created_by,
                UserLlmConfig.provider == prov,
                not_deleted(UserLlmConfig),
            )
        )
        ucfg = r.scalar_one_or_none()
        models = ucfg.selected_models if ucfg else None
        out.append({"provider": prov, "models": models or []})
    return out


def template_summary_from_specs(agent_specs: list, human_specs: list) -> dict[str, Any]:
    return {
        "agent_count": len(agent_specs or []),
        "human_count": len(human_specs or []),
        "agent_names": [a.get("display_name") or "" for a in (agent_specs or [])],
    }
