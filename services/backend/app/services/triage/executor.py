"""根据分诊结果创建单聊会话或群组。

这一层刻意很薄：单聊直接调 ``workbench_service.create_workbench_session``；建群
调 ``workspace_service.create_workspace`` + 逐个 ``add_agent``。后者已经包办了
成员记录、消息通道配置与入群广播，所以这里
只需要额外做两件它不做的事：

1. 显式覆盖 TL —— ``add_agent`` 只在 TL 为空时把首位成员设为 TL；
2. 成员上限与集群约束 —— 自动组建群组时限制成员数量，且 ``add_agent`` 拒绝跨集群成员。

首条消息不在这里发：单聊由前端 ``sendMessage`` 发，群聊由前端
``POST /workspaces/{id}/chat`` 发，与用户手动开聊走同一条链路。
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import not_deleted
from app.models.instance import Instance
from app.schemas.triage import GROUP_MEMBER_MAX
from app.schemas.workspace import AddAgentRequest, WorkspaceCreate

logger = logging.getLogger(__name__)

# 群组默认名称长度：objective 通常是一句话，截断当名字
_NAME_FALLBACK_LIMIT = 16


class GroupFormationError(Exception):
    """建群失败，且已尽力回滚。"""


async def bind_single(
    db: AsyncSession,
    workspace_id: str,
    user_id: str,
    instance_id: str,
    title: str = "",
) -> str:
    """为单个员工创建工作台会话，返回 session_id。"""
    from app.services import workbench_service

    session = await workbench_service.create_workbench_session(
        db, workspace_id, user_id, title=title, instance_id=instance_id,
    )
    return session.id


def _fallback_group_name(objective: str) -> str:
    text = (objective or "").strip().replace("\n", " ")
    if not text:
        return "协作小组"
    return text[:_NAME_FALLBACK_LIMIT]


async def _resolve_cluster(
    db: AsyncSession, member_ids: list[str],
) -> tuple[str, list[str]]:
    """确认成员同集群，返回（集群 id, 按入群顺序保留的成员）。

    跨集群的成员在此被剔除而非报错：planner 已按集群裁过一轮，这里是最后一道
    防线（画像/集群在决策与确认之间可能已变化）。
    """
    rows = (await db.execute(
        select(Instance.id, Instance.cluster_id).where(
            Instance.id.in_(member_ids),
            not_deleted(Instance),
        )
    )).all()
    cluster_of = dict(rows)

    valid = [i for i in member_ids if i in cluster_of]
    if not valid:
        raise GroupFormationError("成员实例不存在")

    # 以首位成员（planner 认为最相关）的集群为准
    cluster_id = cluster_of[valid[0]]
    kept = [i for i in valid if cluster_of[i] == cluster_id]
    if len(kept) != len(valid):
        logger.info(
            "triage.executor: dropped %s cross-cluster members",
            len(valid) - len(kept),
        )
    return cluster_id, kept


async def form_group(
    db: AsyncSession,
    user_id: str,
    member_ids: list[str],
    *,
    coordinator_id: str | None = None,
    name: str = "",
    objective: str = "",
) -> tuple[str, list[str]]:
    """新建工作区并拉入成员，返回（workspace_id, 实际入群的成员）。

    个别成员加入失败不算整体失败（可能刚被删、刚被别人拉走），只要最终有成员
    入群即算成功；一个都没进则删掉空办公室并抛 ``GroupFormationError``。
    """
    from app.services import workspace_service

    cluster_id, members = await _resolve_cluster(db, member_ids)
    members = members[:GROUP_MEMBER_MAX]

    ws_info = await workspace_service.create_workspace(
        db, user_id,
        WorkspaceCreate(
            name=(name.strip() or _fallback_group_name(objective))[:64],
            description=objective[:500],
            cluster_id=cluster_id,
        ),
    )

    joined: list[str] = []
    for instance_id in members:
        try:
            await workspace_service.add_agent(
                db, ws_info.id, AddAgentRequest(instance_id=instance_id), user_id,
            )
            joined.append(instance_id)
        except ValueError as exc:
            logger.warning(
                "triage.executor: add_agent failed ws=%s instance=%s: %s",
                ws_info.id, instance_id, exc,
            )

    if not joined:
        await workspace_service.delete_workspace(db, ws_info.id)
        raise GroupFormationError("没有成员能加入该办公室，已撤销创建")

    tl = coordinator_id if coordinator_id in joined else joined[0]
    await workspace_service.set_coordinator(db, ws_info.id, tl)

    return ws_info.id, joined
