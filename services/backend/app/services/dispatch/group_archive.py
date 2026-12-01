"""调度协作群的自动归档。

「建群即转正」的配套：群一建好就出现在办公室列表里，用户不用再点一次「保存为
群组」。代价是一次性任务留下的群会把列表撑爆 —— 一个月十几个「竞品与法律风险」
之类的群，全是死的。这里按「N 天没有新消息」把它们收起来。

**归档不是删除**：只置 ``archived_at``，群、成员、消息、产物一条不动。用户从任务
会话仍然点得回去（那条会话上挂着 ``dispatch_run.workspace_id``），只是不再占着
办公室列表的位置。删掉才是毁记录，那正是「退回单聊时群保留不删」要避免的事。

只扫**调度建出来的群**（被某条 ``DispatchRun`` 引用过）。用户自己建的办公室是长期
资产，闲置几周不代表该收起来，不归这里管。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.dispatch_run import DispatchRun
from app.models.workspace import Workspace
from app.models.workspace_message import WorkspaceMessage

logger = logging.getLogger(__name__)


async def archive_idle_groups(
    db: AsyncSession, *, idle_days: int | None = None,
) -> list[str]:
    """把闲置的调度群收进归档，返回被归档的 workspace_id。

    「闲置」= 最后一条群消息距今超过 *idle_days* 天；一条消息都没有的群按建群
    时间算 —— 那种群多半是建完就没人说话的空壳，更该收走。

    *idle_days* 留空时取 ``DISPATCH_GROUP_ARCHIVE_DAYS``；置 0 表示关闭自动归档，
    此时直接返回空，不做任何写入。
    """
    days = settings.DISPATCH_GROUP_ARCHIVE_DAYS if idle_days is None else idle_days
    if days <= 0:
        return []

    cutoff = datetime.now(UTC) - timedelta(days=days)
    # 群里最后一条消息的时间。用 outer join 是为了让没有任何消息的群也留在结果里
    # （聚合出 NULL），再用 COALESCE 退回建群时间。
    last_message = (
        select(
            WorkspaceMessage.workspace_id.label("workspace_id"),
            func.max(WorkspaceMessage.created_at).label("last_at"),
        )
        .where(WorkspaceMessage.deleted_at.is_(None))
        .group_by(WorkspaceMessage.workspace_id)
        .subquery()
    )
    dispatch_groups = (
        select(DispatchRun.workspace_id)
        .where(
            DispatchRun.workspace_id.is_not(None),
            DispatchRun.deleted_at.is_(None),
        )
    )

    rows = (await db.execute(
        select(Workspace)
        .outerjoin(last_message, last_message.c.workspace_id == Workspace.id)
        .where(
            Workspace.id.in_(dispatch_groups),
            Workspace.is_workbench.is_(False),
            Workspace.archived_at.is_(None),
            Workspace.deleted_at.is_(None),
            func.coalesce(last_message.c.last_at, Workspace.created_at) < cutoff,
        )
    )).scalars().all()

    if not rows:
        return []
    now = datetime.now(UTC)
    for ws in rows:
        ws.archived_at = now
    await db.commit()
    archived = [ws.id for ws in rows]
    logger.info(
        "dispatch: archived %d idle group(s) after %d days: %s",
        len(archived), days, ", ".join(archived),
    )
    return archived


async def run_group_archive_scanner(session_factory: Any) -> None:
    """长驻协程：定期收走闲置的调度群。

    先睡后扫 —— 后端刚起来那一刻正忙着自愈与下发，归档这种清理不该跟它们抢。
    单次失败只记日志：下一轮还会再来，没有需要补偿的中间状态。
    """
    interval = settings.DISPATCH_GROUP_ARCHIVE_INTERVAL_S
    logger.info(
        "dispatch: group archive scanner started (interval=%.0fs, idle=%dd)",
        interval, settings.DISPATCH_GROUP_ARCHIVE_DAYS,
    )
    while True:
        try:
            await asyncio.sleep(interval)
            async with session_factory() as db:
                await archive_idle_groups(db)
        except asyncio.CancelledError:
            logger.info("dispatch: group archive scanner cancelled")
            break
        except Exception:
            logger.exception("dispatch: group archive scan failed")
