"""会话级 token 硬上限：用量聚合与门禁。

**计量口径**：只计 ``usage_input_tokens + usage_output_tokens``，**不计
``usage_cached_tokens``**。cached 是 input 里被折价复用的那一部分，引擎在
``input_tokens`` 里已经报过一次，再加一遍等于把同一批 token 数两遍。

**两层门禁**：

1. **轮间**（``ensure_session_budget`` / ``ensure_schedule_budget``）——起新一轮
   之前查账。口径是引擎汇报、落在 ``AgentRun`` 上的 input+output，是**权威账目**。
2. **轮内**（``InTurnBudgetGuard``）——一轮跑到一半时查平台 LLM 网关的流水，把
   超出量的上界从「一整轮 agent 执行」压到「一次模型请求」附近。它是**安全上限**，
   不参与记账。

只有轮间那层还在时，一轮可以跑几十次模型请求，超出量就没有实际上界。单轮跑飞
另有墙钟兜底：定时任务的 ``timeout_minutes``、编排的 ``DISPATCH_TOTAL_BUDGET_S``。

**为什么不存已用量**：``BudgetStatus.used`` 每次实时聚合 ``AgentRun``，不落冗余
列。这样账目只有一个来源，不会和 run 表对不上；「调高预算自动恢复」也直接由
派生量落出来，没有暂停状态要维护、要清。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BudgetExhaustedError
from app.models.agent_run import AgentRun
from app.models.instance_schedule import InstanceSchedule
from app.models.llm_usage_log import LlmUsageLog
from app.models.workbench_session import WorkbenchSession


@dataclass(frozen=True)
class BudgetStatus:
    """某个聚合范围（一条会话 / 一个定时任务）的预算现状。"""

    # None = 没挂预算，此时 exhausted 恒为 False
    limit: int | None
    used: int

    @property
    def exhausted(self) -> bool:
        return self.limit is not None and self.used >= self.limit

    @property
    def remaining(self) -> int | None:
        if self.limit is None:
            return None
        return max(0, self.limit - self.used)


async def session_tokens_used(db: AsyncSession, session_id: str) -> int:
    """一条会话迄今消耗的 token（input + output，不含 cached）。

    软删除的 run 不计——它们已经不在用户能看到的账目里了。
    """
    total = await db.scalar(
        select(
            func.coalesce(
                func.sum(AgentRun.usage_input_tokens + AgentRun.usage_output_tokens), 0,
            )
        ).where(
            AgentRun.session_id == session_id,
            AgentRun.deleted_at.is_(None),
        )
    )
    return int(total or 0)


async def schedule_tokens_used(db: AsyncSession, schedule_id: str) -> int:
    """一个定时任务历次触发累计消耗的 token。

    定时任务每次触发新建一条会话（``instance_schedule_service`` 里
    ``create_workbench_session``），所以累计量要跨会话求和。串起来的键是
    ``WorkbenchSession.schedule_id``。
    """
    total = await db.scalar(
        select(
            func.coalesce(
                func.sum(AgentRun.usage_input_tokens + AgentRun.usage_output_tokens), 0,
            )
        )
        .select_from(AgentRun)
        .join(WorkbenchSession, WorkbenchSession.id == AgentRun.session_id)
        .where(
            WorkbenchSession.schedule_id == schedule_id,
            AgentRun.deleted_at.is_(None),
        )
    )
    return int(total or 0)


async def schedule_tokens_used_map(
    db: AsyncSession, schedule_ids: list[str],
) -> dict[str, int]:
    """批量版 ``schedule_tokens_used``，给列表接口用（避免 N+1）。"""
    if not schedule_ids:
        return {}
    rows = (await db.execute(
        select(
            WorkbenchSession.schedule_id,
            func.coalesce(
                func.sum(AgentRun.usage_input_tokens + AgentRun.usage_output_tokens), 0,
            ),
        )
        .select_from(WorkbenchSession)
        .join(AgentRun, AgentRun.session_id == WorkbenchSession.id)
        .where(
            WorkbenchSession.schedule_id.in_(schedule_ids),
            AgentRun.deleted_at.is_(None),
        )
        .group_by(WorkbenchSession.schedule_id)
    )).all()
    return {sid: int(used or 0) for sid, used in rows}


async def session_budget_status(
    db: AsyncSession, session: WorkbenchSession,
) -> BudgetStatus:
    """没挂预算时跳过聚合查询——绝大多数会话都走这条路。"""
    if session.budget_tokens is None:
        return BudgetStatus(limit=None, used=0)
    return BudgetStatus(
        limit=session.budget_tokens,
        used=await session_tokens_used(db, session.id),
    )


async def session_budget_status_by_id(db: AsyncSession, session_id: str) -> BudgetStatus:
    """只拿得到 ``session_id`` 时的入口（调度编排的委派循环只有 ``DispatchRun``）。

    会话查不到时按「无预算」处理：查不到会话说明调用方的上下文已经不成立了，
    在这里编一个「超预算」把正在跑的编排掐掉，方向是错的。
    """
    session = await db.get(WorkbenchSession, session_id)
    if session is None:
        return BudgetStatus(limit=None, used=0)
    return await session_budget_status(db, session)


async def schedule_budget_status(
    db: AsyncSession, schedule: InstanceSchedule,
) -> BudgetStatus:
    if schedule.budget_tokens is None:
        return BudgetStatus(limit=None, used=0)
    return BudgetStatus(
        limit=schedule.budget_tokens,
        used=await schedule_tokens_used(db, schedule.id),
    )


async def ensure_session_budget(db: AsyncSession, session: WorkbenchSession) -> BudgetStatus:
    """开启新一轮工作前的门禁。超限抛 ``BudgetExhaustedError``（409）。

    只拦「开启新工作」的入口。结算类动作——审批答复、abort、pause/resume——
    即便预算已尽也必须放行：待批准的请求仍然需要一个答复，否则 run 挂在那里
    没人能收尾。这与 Managed Agents 的白名单口径一致。
    """
    status = await session_budget_status(db, session)
    if status.exhausted:
        raise BudgetExhaustedError(
            limit=status.limit or 0, used=status.used, scope="session",
        )
    return status


async def ensure_schedule_budget(
    db: AsyncSession, schedule: InstanceSchedule,
) -> BudgetStatus:
    """定时任务触发前的门禁。超限抛 ``BudgetExhaustedError``（409）。"""
    status = await schedule_budget_status(db, schedule)
    if status.exhausted:
        raise BudgetExhaustedError(
            limit=status.limit or 0, used=status.used, scope="schedule",
        )
    return status


# ── 轮内门禁 ────────────────────────────────────────────────────────────────

#: 轮内复查的最小间隔（秒）。查一次是一条带索引的聚合，但一轮里帧可能几百上千，
#: 每帧都查是纯浪费。8 秒对应的敞口约等于一到两次模型请求。
IN_TURN_POLL_S = 8.0


async def db_now(db: AsyncSession) -> datetime:
    """取**数据库**的当前时间。

    轮内门禁要按时间窗切 ``llm_usage_logs``，而那张表的 ``created_at`` 是
    ``server_default=now()`` 落的。后端与数据库之间哪怕只差几秒，用本地时钟当窗口
    左界都会漏记或多记一段。
    """
    return await db.scalar(select(func.now()))


async def instance_tokens_since(
    db: AsyncSession, instance_id: str, since: datetime,
) -> int:
    """某个实例自 ``since`` 起在平台 LLM 网关上花掉的 token。

    口径是 ``prompt + completion``，与 ``AgentRun`` 那套 input+output 对齐，
    **不用 ``total_tokens``**：那一列历史上对 ``anthropic-messages`` 这类不回报
    total 的 provider 记的是 0（网关已补上兜底，但旧数据补不回来）。
    """
    total = await db.scalar(
        select(
            func.coalesce(
                func.sum(LlmUsageLog.prompt_tokens + LlmUsageLog.completion_tokens), 0,
            )
        ).where(
            LlmUsageLog.instance_id == instance_id,
            LlmUsageLog.created_at >= since,
        )
    )
    return int(total or 0)


class InTurnBudgetGuard:
    """轮内预算门禁：一轮 agent 执行跑到一半时，拦住已经烧超的 run。

    **信号来自平台自己的 LLM 网关，不是引擎。**1.4.9 的 DataAgent 镜像里
    ``status`` 帧虽然在类型上声明了 ``tokens?: number``，但**所有发出点都没填过**
    （只有 ``canStop`` 填了，``ws/handler.ts:591``），引擎唯一的用量信号是每轮一次
    的 CLI ``result``。真正落在模型请求之间的只有 ``llm_usage_logs``：实例的每一次
    模型请求都要从 ``services/llm-proxy`` 过，记完账才回。

    **归因是实例级的，会多算——这是有意的。**网关只认 ``wp_api_key``，也就是只认
    实例，认不出会话：引擎的 ``set_runtime_config`` 只能换 ``providerId``，换不了
    key，没法给每条会话发一把独立的网关 token（那要等 P1-E-2）。于是本轮开始之后
    这个实例的**所有**模型开销都算到这一轮头上：同实例的另一条会话、托管的 IM 渠道、
    引擎内置的定时任务都会把这个数抬高。

    多算只会让门禁**提前**触发，不会让它漏。对一个安全上限来说这是对的方向——预算
    说的是「别超过 X」，宁可早收一点。而且**账目不受影响**：run 上记的用量始终来自
    引擎汇报的本轮真实用量，用户看到的仍是这一轮真花了多少；调高预算即可继续。
    """

    def __init__(
        self,
        *,
        instance_id: str,
        status: BudgetStatus,
        since: datetime,
        poll_interval_s: float = IN_TURN_POLL_S,
    ) -> None:
        self.instance_id = instance_id
        self.limit = status.limit
        self.used_before = status.used
        self.since = since
        self._poll_interval_s = poll_interval_s
        self._next_poll = time.monotonic() + poll_interval_s
        self._tripped = False

    @property
    def armed(self) -> bool:
        """没挂预算就整个不工作，一次查询都不发——绝大多数会话都是这种。"""
        return self.limit is not None and bool(self.instance_id)

    async def tripped(self, db: AsyncSession) -> bool:
        """本轮是否已经烧穿预算。调用方可以每帧都问，节流在这里面。"""
        if self._tripped or not self.armed:
            return self._tripped
        now = time.monotonic()
        if now < self._next_poll:
            return False
        self._next_poll = now + self._poll_interval_s
        spent = await instance_tokens_since(db, self.instance_id, self.since)
        self._tripped = self.used_before + spent >= (self.limit or 0)
        return self._tripped


async def in_turn_guard(
    db: AsyncSession, *, instance_id: str, status: BudgetStatus,
) -> InTurnBudgetGuard:
    """按当前预算现状建一个轮内门禁。没挂预算时不查数据库时间。"""
    since = datetime.min if status.limit is None else await db_now(db)
    return InTurnBudgetGuard(instance_id=instance_id, status=status, since=since)
