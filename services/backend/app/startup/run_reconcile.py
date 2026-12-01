"""启动时收敛上一个进程遗留的在途 run。

工作台一轮对话是在 SSE 请求的生成器里同步驱动的（见
``app/api/portal/workbench.py`` 的隧道消费循环）：进程一没，那个协程连同
``TunnelAdapter._instance_streams`` 里的队列一起消失，实例后来发上来的
``chat.response.done`` / ``error`` 再也找不到落点，run 就永远停在 ``running``
——前端的"生成回复中"一直转，挂预算的会话也永远算不出这一轮烧了多少。

2026-09-09 一次 backend 重新部署撞上在途对话之后，库里积压了 46 条这样的
僵尸 run，最早的能追到几个月前。

收敛走 emitter 的正常失败收尾而不是直接 UPDATE：``run_error`` 会写一条前端
认得的 ``run.error`` 事件、把 ``last_event_id`` 对齐、并把本轮推到
``in_progress`` 的黑板任务一并标为受阻（见
``AgentEventEmitter._finalize``）——这三件事漏掉任何一件，页面或任务面板就
仍然是脏的。
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)

# ``start()`` 之后、``_finalize()`` 之前的 run 都停在 running；pending 是模型
# 的字段默认值，正常路径落不到库里，一并兜住免得漏。
_UNFINISHED_STATUSES = ("running", "pending")

# 前端直接展示这句，所以写成用户看得懂的话，并且要说清下一步做什么。
_ERROR_MESSAGE = "平台已重启，本轮运行中断，请重新发送消息"


async def reconcile_stale_runs(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """把上一个进程留下的在途 run 收敛为 failed。异常只告警，不挡启动。"""
    try:
        await _do_reconcile(session_factory)
    except Exception:
        logger.warning("在途 run 收敛跳过（异常）", exc_info=True)


async def _do_reconcile(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.models.agent_run import AgentRun

    async with session_factory() as db:
        run_ids = (await db.execute(
            select(AgentRun.id).where(
                AgentRun.status.in_(_UNFINISHED_STATUSES),
                AgentRun.finished_at.is_(None),
                AgentRun.deleted_at.is_(None),
            ).order_by(AgentRun.started_at)
        )).scalars().all()

    if not run_ids:
        logger.info("在途 run 收敛：无遗留 run")
        return

    settled = 0
    for run_id in run_ids:
        # 一条一个 session：收尾失败要 rollback，共用 session 的话前一条的
        # 回滚会把后面待处理的 ORM 对象一起打成过期态，异步下再访问属性就是
        # MissingGreenlet。run 之间本来也互不相干。
        if await _settle_one(session_factory, run_id):
            settled += 1

    logger.info("在途 run 收敛完成：%d/%d 条已标记为失败", settled, len(run_ids))


async def _settle_one(
    session_factory: async_sessionmaker[AsyncSession], run_id: str,
) -> bool:
    from app.models.agent_run import AgentRun
    from app.services.agent_event_emitter import AgentEventEmitter

    try:
        async with session_factory() as db:
            run = await db.get(AgentRun, run_id)
            if run is None:
                return False
            emitter = await AgentEventEmitter.for_existing_run(db, run)
            # retryable：这一轮是被平台重启打断的，不是内容本身有问题，重发一定
            # 是合理的下一步。用量按 0 记——收尾帧没收到，真实用量无从得知。
            await emitter.run_error(_ERROR_MESSAGE, retryable=True)
        return True
    except Exception:
        # 单条收不掉不该拖累其余的，下次启动还会再撞见它。
        logger.warning("在途 run %s 收敛失败", run_id, exc_info=True)
        return False
