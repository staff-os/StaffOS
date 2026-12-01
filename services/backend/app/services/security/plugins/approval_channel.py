"""Approval Channel plugin — human-in-the-loop approval for tool execution.

Runs in the Before phase. Checks trust policies and, if no permanent grant
exists, creates a DecisionRecord and waits for human approval. Communicates
the pending/resolved state back to the runtime security layer via the
WebSocket response flow managed by security_ws.py.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from ..types import (
    AfterResult,
    BeforeAction,
    BeforeResult,
    ExecutionContext,
    ExecutionResult,
    Finding,
    Severity,
)

logger = logging.getLogger(__name__)

POLL_INTERVAL = 2.0
MAX_WAIT = 600.0

# 与 app.services.tool_permissions 同名常量。这里重复一份是为了避免在模块顶层
# 引入 service 层（插件是被 loader 动态实例化的，顶层导入会把整条 ORM 依赖链
# 提前拉进来）。
ALWAYS_ALLOW = "always_allow"
ALWAYS_ASK = "always_ask"


class ApprovalChannelPlugin:
    def __init__(self, priority: int = 5) -> None:
        self._id = "approval-channel"
        self._priority = priority
        self._action_types: list[str] | None = None

    @property
    def id(self) -> str:
        return self._id

    @property
    def priority(self) -> int:
        return self._priority

    async def initialize(self, config: dict[str, Any]) -> None:
        self._action_types = config.get("action_types")

    async def destroy(self) -> None:
        pass

    async def before_execute(self, ctx: ExecutionContext) -> BeforeResult:
        action_type = f"tool:{ctx.tool_name}"

        if self._action_types is not None and ctx.tool_name not in self._action_types:
            return BeforeResult()

        if not ctx.workspace_id or not ctx.agent_instance_id:
            return BeforeResult()

        # 事前声明的策略先说话：说 always_allow 就直接放行，连 TrustPolicy 都不用
        # 查。这是 P1-4 的要点——「这个智能体被允许做什么」应该由一份声明回答，而
        # 不是由「历史上被授予过什么」倒推。
        if await self._resolve_config(ctx) == ALWAYS_ALLOW:
            return BeforeResult()

        is_trusted = await self._check_trust(ctx.workspace_id, ctx.agent_instance_id, action_type)
        if is_trusted:
            return BeforeResult()

        decision = await self._request_approval(ctx, action_type)

        if decision == "allow_once" or decision == "allow_always":
            return BeforeResult(
                message=f"Approved by supervisor ({decision})",
            )

        return BeforeResult(
            action=BeforeAction.DENY,
            reason=f"Human denied: {action_type}",
            message="This action was denied by your supervisor. Please try a different approach.",
            findings=[Finding(
                plugin_id=self._id,
                category="APPROVAL_DENIED",
                severity=Severity.HIGH,
                message=f"Tool '{ctx.tool_name}' execution denied by human reviewer",
            )],
        )

    async def after_execute(self, ctx: ExecutionContext, result: ExecutionResult) -> AfterResult:
        return AfterResult()

    async def _resolve_config(self, ctx: ExecutionContext) -> str:
        """这个工具的事前档位：``always_allow`` / ``always_ask``。

        ``ctx.metadata['source']`` 由调用方标注工具来源（``mcp`` / ``builtin``）。
        **拿不到时按 ``mcp`` 算**——MCP 那一档默认要问，未知来源当成需要问是安全的
        失败方向；反过来会让一个来路不明的工具静默获得执行权。

        解析出任何问题都回落到 ``always_ask``：这条路上的失败方向必须是「多问一
        次」，不能是「悄悄放行」。
        """
        try:
            from app.core.deps import async_session_factory
            from app.models.instance import Instance
            from app.services.tool_permissions import (
                SOURCE_MCP,
                policy_for,
                resolve_config,
            )

            source = str((ctx.metadata or {}).get("source") or SOURCE_MCP)
            async with async_session_factory() as db:
                instance = await db.get(Instance, ctx.agent_instance_id)
                if instance is None:
                    return ALWAYS_ASK
                policy = await policy_for(db, instance)
            return resolve_config(policy, ctx.tool_name, source)
        except Exception:
            logger.error(
                "permission policy lookup failed, defaulting to ask", exc_info=True,
            )
            return ALWAYS_ASK

    async def _check_trust(self, workspace_id: str, agent_instance_id: str, action_type: str) -> bool:
        try:
            from sqlalchemy import select

            from app.core.deps import async_session_factory
            from app.models.base import not_deleted
            from app.models.trust_policy import TrustPolicy

            async with async_session_factory() as db:
                result = await db.execute(
                    select(TrustPolicy).where(
                        TrustPolicy.workspace_id == workspace_id,
                        TrustPolicy.agent_instance_id == agent_instance_id,
                        TrustPolicy.action_type == action_type,
                        TrustPolicy.grant_type == "always",
                        not_deleted(TrustPolicy),
                    ).limit(1)
                )
                return result.scalar_one_or_none() is not None
        except Exception:
            logger.error("Trust policy check failed, defaulting to DENY", exc_info=True)
            return False

    async def _request_approval(self, ctx: ExecutionContext, action_type: str) -> str:
        try:
            import uuid

            from app.core.deps import async_session_factory
            from app.models.decision_record import DecisionRecord

            record_id = str(uuid.uuid4())

            async with async_session_factory() as db:
                record = DecisionRecord(
                    id=record_id,
                    workspace_id=ctx.workspace_id,
                    agent_instance_id=ctx.agent_instance_id,
                    decision_type=action_type,
                    context_summary=f"Tool '{ctx.tool_name}' execution requires approval",
                    proposal={"tool_name": ctx.tool_name, "params": ctx.params},
                    outcome="pending",
                )
                db.add(record)
                await db.commit()

            return await self._poll_decision(record_id)
        except Exception:
            logger.error("Approval request failed, defaulting to DENY", exc_info=True)
            return "deny"

    async def _poll_decision(self, record_id: str) -> str:
        from sqlalchemy import select

        from app.core.deps import async_session_factory
        from app.models.decision_record import DecisionRecord

        elapsed = 0.0
        while elapsed < MAX_WAIT:
            await asyncio.sleep(POLL_INTERVAL)
            elapsed += POLL_INTERVAL

            try:
                async with async_session_factory() as db:
                    result = await db.execute(
                        select(DecisionRecord).where(
                            DecisionRecord.id == record_id,
                            DecisionRecord.deleted_at.is_(None),
                        )
                    )
                    record = result.scalar_one_or_none()
                    if record and record.outcome != "pending":
                        if record.outcome == "success":
                            comment = (record.review_comment or "").lower()
                            if "always" in comment:
                                return "allow_always"
                            return "allow_once"
                        return "deny"
            except Exception:
                logger.debug("Poll decision error", exc_info=True)

        logger.warning("Approval timed out for record %s", record_id)
        return "deny"
