"""审计原文的保留期清理。

留原文是审计能回答「提示词里到底发了什么」的前提，但它同时是这套数据里唯一
会无限膨胀的部分 —— 一次对话几十个 32KB 的 body，不清理迟早把库撑爆。

清理只砍原文，**不砍记录**：``llm_usage_logs`` 的行、token、耗时、状态码、
以及原文的 sha256 全部留着。过了保留期你仍然知道「这一轮调了什么模型、
花了多少、成没成」，只是看不到内容了；指纹还在，事后拿到别处的副本还能核对
是不是同一份。这和「删掉记录」是两件完全不同的事。

同期清理 ``agent_run_events`` 里的 delta 类事件：逐 token 的片段只对实时流
有意义，最终文本早已落在消息表里，留着纯属占地方。
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, update

from app.models.agent_run_event import AgentRunEvent
from app.models.llm_usage_log import LlmUsageLog

logger = logging.getLogger(__name__)

# 与 agent_trace_service._DELTA_TYPES 同源。那边是「不展示」，这边是「不保留」，
# 两个清单必须一致：展示端已经不看的东西才可以清掉。
_DELTA_EVENT_TYPES = ("message.delta", "thinking.delta", "tool.args_delta")


class TraceRetentionRunner:
    """按保留期清理审计原文。默认每 6 小时扫一次。"""

    def __init__(self, session_factory, *, retention_days: int, check_interval: int = 6 * 3600):
        self._session_factory = session_factory
        self._retention_days = retention_days
        self._interval = check_interval
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._retention_days <= 0:
            # 0 = 永久保留。合规要求长留存的场合是合法配置，不是没配 ——
            # 这时候连任务都不该起，免得看日志的人以为清理在跑。
            logger.info("TraceRetentionRunner 未启用（保留期 <= 0，原文永久保留）")
            return
        self._task = asyncio.create_task(self._loop())
        logger.info(
            "TraceRetentionRunner started (保留期=%d 天, 间隔=%ds)",
            self._retention_days, self._interval,
        )

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("TraceRetentionRunner stopped")

    async def _loop(self) -> None:
        while True:
            try:
                await self._purge()
                await asyncio.sleep(self._interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception("TraceRetentionRunner error: %s", e)
                await asyncio.sleep(300)

    async def _purge(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=self._retention_days)
        async with self._session_factory() as db:
            bodies = await purge_llm_bodies(db, cutoff)
            deltas = await purge_delta_events(db, cutoff)
            await db.commit()
        if bodies or deltas:
            logger.info(
                "审计保留期清理完成：清空 %d 条原文，删除 %d 条 delta 事件（早于 %s）",
                bodies, deltas, cutoff.isoformat(),
            )


async def purge_llm_bodies(db, cutoff: datetime) -> int:
    """清空过期原文，保留其余全部字段。

    只挑「还有原文的」行来更新，让重复执行变成空操作 —— 否则每轮扫描都会把
    早就清干净的历史行再写一遍。
    """
    result = await db.execute(
        update(LlmUsageLog)
        .where(
            LlmUsageLog.created_at < cutoff,
            (LlmUsageLog.request_body.is_not(None)) | (LlmUsageLog.response_body.is_not(None)),
        )
        .values(request_body=None, response_body=None)
    )
    return result.rowcount or 0


async def purge_delta_events(db, cutoff: datetime) -> int:
    """删除过期的逐 token 事件。"""
    result = await db.execute(
        delete(AgentRunEvent).where(
            AgentRunEvent.ts < cutoff,
            AgentRunEvent.type.in_(_DELTA_EVENT_TYPES),
        )
    )
    return result.rowcount or 0
