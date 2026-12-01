"""智能体分诊 API — 用户只描述要解决的问题，由平台决定谁来做。

``POST /workbench/triage`` 用 SSE 流式播报分诊过程（召回 → 决策 → 落地），
因为召回要懒补画像、决策要打 LLM，整体可能几秒到十几秒，一次性等待的体验很差。

事件名统一为 ``triage``，payload 里用 ``type`` 区分阶段：
``started`` / ``candidates`` / ``decided`` / ``confirm_required`` / ``ready`` / ``failed``。
不复用 ``agent_event_emitter``：那套绑定 AgentRun 且 event_id 要落库，分诊不是
一次 agent 执行。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import async_session_factory, get_db
from app.core.exceptions import BadRequestError, ForbiddenError, NotFoundError
from app.core.security import get_current_user
from app.models.base import not_deleted
from app.models.instance import Instance
from app.models.triage_decision import TriageDecision, TriageStatus
from app.models.user import User
from app.schemas.common import ApiResponse
from app.schemas.triage import (
    GROUP_MEMBER_MAX,
    CandidateOut,
    ProfileRefreshRequest,
    ProfileRefreshResult,
    TriageConfirmRequest,
    TriageDecisionOut,
    TriagePlan,
    TriageRequest,
)
from app.services import llm_internal
from app.services.knowledge import embedding
from app.services.triage import (
    capability_profile,
    executor,
    matcher,
    objective_hash,
    planner,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# 同一用户重复提交同一目标时的复用窗口：避免连点建出多个空办公室
_IDEMPOTENCY_WINDOW = timedelta(minutes=30)


def _sse(payload: dict[str, Any]) -> str:
    return f"event: triage\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _decision_out(
    record: TriageDecision,
    plan: TriagePlan | None = None,
    candidates: list[CandidateOut] | None = None,
) -> TriageDecisionOut:
    return TriageDecisionOut(
        id=record.id,
        objective=record.objective,
        decision=record.decision,  # type: ignore[arg-type]
        status=record.status,
        chosen_ids=list(record.chosen_ids or []),
        coordinator_id=record.coordinator_id,
        confidence=record.confidence,
        reason=record.reason,
        group_name=plan.group_name if plan else "",
        llm_used=record.llm_used,
        needs_confirm=(
            plan.needs_confirm if plan else record.status == TriageStatus.pending
        ),
        candidates=candidates or [],
        result_session_id=record.result_session_id,
        result_workspace_id=record.result_workspace_id,
    )


async def _find_reusable(
    db: AsyncSession, user_id: str, obj_hash: str,
) -> TriageDecision | None:
    """短窗口内同一目标已落地过 group 的话直接复用，避免重复建办公室。

    只复用 group：single 每次新建会话是符合预期的（用户可能想再开一个），而重复
    建办公室会留下一堆同名空群。
    """
    since = datetime.now(timezone.utc) - _IDEMPOTENCY_WINDOW
    return (await db.execute(
        select(TriageDecision).where(
            TriageDecision.user_id == user_id,
            TriageDecision.objective_hash == obj_hash,
            TriageDecision.decision == "group",
            TriageDecision.status == TriageStatus.done,
            TriageDecision.created_at >= since,
            not_deleted(TriageDecision),
        ).order_by(TriageDecision.created_at.desc()).limit(1)
    )).scalars().first()


async def _workbench_workspace_id(db: AsyncSession, user: User) -> str:
    from app.services import workbench_service

    wb = await workbench_service.ensure_workbench(db, user)
    return wb["workspace_id"]


@router.post("")
async def triage(
    data: TriageRequest,
    current_user: User = Depends(get_current_user),
):
    """按用户描述的问题自动分派 AI 员工，SSE 流式播报过程。"""
    objective = data.objective.strip()
    if not objective:
        raise BadRequestError("请先描述要解决的问题", "errors.triage.empty_objective")

    async def stream():
        # SSE 生成器在请求依赖关闭后才跑完，必须用独立会话
        async with async_session_factory() as db:
            # 失败事件要把已经召回到的候选一起带回去：只要候选拿到了，用户就还能
            # 一键点选，不必退回「自己去翻员工列表」。
            recalled: list[dict[str, Any]] = []
            try:
                yield _sse({"type": "started", "objective": objective})

                obj_hash = objective_hash(objective)
                reusable = await _find_reusable(db, current_user.id, obj_hash)
                if reusable is not None:
                    yield _sse({
                        "type": "ready",
                        "reused": True,
                        "decision": _decision_out(reusable).model_dump(),
                    })
                    return

                candidates = await matcher.recall_candidates(
                    db, current_user.id, objective,
                )
                recalled = [c.to_dict() for c in candidates]
                yield _sse({"type": "candidates", "candidates": recalled})

                plan = await planner.decide(db, objective, candidates)

                record = TriageDecision(
                    user_id=current_user.id,
                    objective=objective,
                    objective_hash=obj_hash,
                    decision=plan.decision,
                    candidate_ids=[c.instance_id for c in candidates],
                    chosen_ids=plan.chosen_ids,
                    coordinator_id=plan.coordinator_id,
                    confidence=plan.confidence,
                    reason=plan.reason,
                    llm_used=plan.llm_used,
                    status=TriageStatus.pending,
                )
                db.add(record)
                await db.commit()
                await db.refresh(record)

                candidates_out = [CandidateOut(**c.to_dict()) for c in candidates]
                yield _sse({
                    "type": "decided",
                    "decision": _decision_out(record, plan, candidates_out).model_dump(),
                })

                # 置信度足够的单聊直接落地；建群与低置信度一律等用户确认
                if plan.decision == "single" and not plan.needs_confirm:
                    workspace_id = await _workbench_workspace_id(db, current_user)
                    session_id = await executor.bind_single(
                        db, workspace_id, current_user.id,
                        plan.chosen_ids[0], title=objective[:24],
                    )
                    record.status = TriageStatus.done
                    record.result_session_id = session_id
                    record.result_workspace_id = workspace_id
                    await db.commit()
                    await db.refresh(record)
                    yield _sse({
                        "type": "ready",
                        "reused": False,
                        "decision": _decision_out(
                            record, plan, candidates_out,
                        ).model_dump(),
                    })
                    return

                yield _sse({
                    "type": "confirm_required",
                    "decision": _decision_out(
                        record, plan, candidates_out,
                    ).model_dump(),
                })
            except Exception as exc:  # noqa: BLE001 — SSE 里抛异常前端只看到断流
                logger.error("triage stream failed: %s", exc, exc_info=True)
                # 候选已召回说明只是「判断/落地」这一段挂了，让用户直接点选即可；
                # 连候选都没拿到才是整条链路不可用，只能提示重试。
                if recalled:
                    message = "自动判断没能完成，请稍后重试"
                    message_key = "errors.triage.decide_failed"
                else:
                    message = "智能分派暂时不可用，请稍后重试"
                    message_key = "errors.triage.unavailable"
                yield _sse({
                    "type": "failed",
                    "message": message,
                    "message_key": message_key,
                    "retryable": True,
                    "candidates": recalled,
                })

    return StreamingResponse(stream(), media_type="text/event-stream")


@router.post("/{decision_id}/confirm", response_model=ApiResponse[TriageDecisionOut])
async def confirm_triage(
    decision_id: str,
    data: TriageConfirmRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """确认或否决一次分诊结论；确认后真正建会话/建办公室。"""
    record = (await db.execute(
        select(TriageDecision).where(
            TriageDecision.id == decision_id, not_deleted(TriageDecision),
        )
    )).scalar_one_or_none()
    if record is None:
        raise NotFoundError("分诊记录不存在", "errors.triage.decision_not_found")
    if record.user_id != current_user.id:
        raise ForbiddenError("无权操作该分诊记录", "errors.triage.forbidden")
    if record.status != TriageStatus.pending:
        raise BadRequestError("该分诊结论已处理", "errors.triage.already_handled")

    if not data.approved:
        record.status = TriageStatus.rejected
        await db.commit()
        await db.refresh(record)
        return ApiResponse(data=_decision_out(record))

    member_ids = data.agent_ids or list(record.chosen_ids or [])
    if not member_ids:
        raise BadRequestError("请先选择 AI 员工", "errors.triage.no_agents")
    member_ids = member_ids[:GROUP_MEMBER_MAX]

    # 用户可能改选了别人，权限必须逐个复核
    await _ensure_all_conversable(db, current_user, member_ids)

    try:
        if len(member_ids) == 1:
            workspace_id = await _workbench_workspace_id(db, current_user)
            session_id = await executor.bind_single(
                db, workspace_id, current_user.id, member_ids[0],
                title=record.objective[:24],
            )
            record.decision = "single"
            record.chosen_ids = member_ids
            record.coordinator_id = None
            record.result_session_id = session_id
            record.result_workspace_id = workspace_id
        else:
            coordinator = data.coordinator_id or record.coordinator_id
            workspace_id, joined = await executor.form_group(
                db, current_user.id, member_ids,
                coordinator_id=coordinator,
                name=data.group_name,
                objective=record.objective,
            )
            record.decision = "group"
            record.chosen_ids = joined
            record.coordinator_id = (
                coordinator if coordinator in joined else joined[0]
            )
            record.result_workspace_id = workspace_id
        record.status = TriageStatus.done
    except (executor.GroupFormationError, ValueError) as exc:
        record.status = TriageStatus.failed
        record.reason = str(exc)
        await db.commit()
        raise BadRequestError(str(exc), "errors.triage.execute_failed") from exc

    await db.commit()
    await db.refresh(record)
    return ApiResponse(data=_decision_out(record))


async def _ensure_all_conversable(
    db: AsyncSession, current_user: User, instance_ids: list[str],
) -> None:
    """逐个复核对话权限，口径与工作台单聊一致。"""
    from app.services import instance_member_service, workbench_service

    for instance_id in instance_ids:
        inst = await workbench_service.get_instance_by_id(db, instance_id)
        if inst is None:
            raise NotFoundError(
                "AI 员工实例不存在", "errors.workbench.instance_not_found",
            )
        await instance_member_service.check_instance_visible(
            instance_id, current_user, db,
        )


@router.post("/profiles/refresh", response_model=ApiResponse[ProfileRefreshResult])
async def refresh_profiles(
    data: ProfileRefreshRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """批量回填能力画像。冷启动或换了 LLM 后用它把画像一次性补齐。

    只回填当前用户可对话的实例，避免普通成员借此触发全站的 LLM 调用。

    进来先清掉上游冷却：这个接口的用途就是「刚把模型配对，来补齐画像」，让它撞上
    前一套坏配置留下的冷却、整批降级返回，等于这个按钮点了个寂寞。
    """
    from app.services import workbench_service

    llm_internal.reset_cooldown()
    embedding.reset_cooldown()

    bindable = {
        b["id"] for b in await workbench_service.list_bindable_instances(
            db, current_user.id,
        )
    }
    if data.instance_ids:
        target_ids = [i for i in data.instance_ids if i in bindable]
    else:
        target_ids = list(bindable)

    if not target_ids:
        return ApiResponse(data=ProfileRefreshResult(
            refreshed=0, skipped=0, failed=0,
        ))

    valid_ids = (await db.execute(
        select(Instance.id).where(
            Instance.id.in_(target_ids),
            not_deleted(Instance),
        )
    )).scalars().all()

    refreshed = failed = 0
    for instance_id in valid_ids:
        try:
            profile = await capability_profile.refresh_profile(
                db, instance_id, force=data.force,
            )
        except Exception as exc:  # noqa: BLE001 — 单个失败不该中断整批
            logger.warning(
                "triage: refresh profile failed instance=%s: %s", instance_id, exc,
            )
            failed += 1
            continue
        if profile is None:
            failed += 1
        else:
            refreshed += 1
    await db.commit()

    return ApiResponse(data=ProfileRefreshResult(
        refreshed=refreshed,
        skipped=len(target_ids) - len(valid_ids),
        failed=failed,
    ))
