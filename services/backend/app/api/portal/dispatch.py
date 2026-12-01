"""统一工作入口 API — 用户只描述目标，平台决定谁来做并把活干完。

与 ``portal/triage.py`` 的分界：triage 判断完就把用户送去对应会话／办公室；
这里判断完继续在同一条任务会话里执行、收结果、汇总。

主要端点：

- ``POST /workbench/dispatch``（SSE）—— 起一轮调度。没传 session_id 就新建一条
  ``kind == dispatch`` 的任务会话，同一条会话可反复调用（多轮重新分派）。
- ``POST /workbench/dispatch/{run_id}/confirm``（SSE）—— 建群方案卡的出口。
  确认后建群、拉人、执行；否决则不建群、由通用助手自己做完这一轮。两条路都开流。
- ``POST /workbench/dispatch/{run_id}/hand-back`` —— 群建好之后的「退回单聊继续」。
  群保留不删，本轮标记 abandoned。
- ``GET /workbench/dispatch/{run_id}`` —— 拉一条编排的当前状态，用于刷新恢复。

两个 SSE 端点吐同样的事件词表（见 ``services/dispatch/orchestrator``）：
``event: agent`` 走标准 AgentEvent 协议，``event: dispatch`` 走编排层元信息。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import async_session_factory, get_db
from app.core.exceptions import BadRequestError, ForbiddenError, NotFoundError
from app.core.security import get_current_user
from app.models.base import not_deleted
from app.models.dispatch_run import DispatchRun, DispatchState
from app.models.triage_decision import TriageDecision
from app.models.user import User
from app.models.workbench_session import SessionKind, WorkbenchSession
from app.schemas.common import ApiResponse
from app.schemas.triage import GROUP_MEMBER_MAX, OBJECTIVE_MAX, CandidateOut
from app.services.dispatch import orchestrator
from app.services.triage import matcher
from app.services.tunnel.adapter import sanitize_approval_level

logger = logging.getLogger(__name__)

router = APIRouter()

# 任务会话标题用目标的前若干字，与 triage 落地单聊的口径一致
_TITLE_LIMIT = 24


class DispatchRequest(BaseModel):
    objective: str = Field(min_length=1, max_length=OBJECTIVE_MAX)
    # 留空则新建一条任务会话；传了则在该会话里再起一轮
    session_id: str | None = None
    # 随这一轮目标带上的附件（已上传到本会话工作区）。与单聊同一套语义 ——
    # 任务会话也是一条正经会话，用户能传文件。
    file_ids: list[str] = Field(default_factory=list)
    # 工具审批档位（smart / off / strict），非法值丢弃，见 sanitize_approval_level
    approval_level: str | None = None


class DispatchConfirmRequest(BaseModel):
    approved: bool
    # 用户改选的执行者；留空则用决策原本的 chosen_ids
    agent_ids: list[str] = Field(default_factory=list)
    # 建群方案卡上「补充说明」里填的话，并入群里的开场与首条群消息
    note: str = Field(default="", max_length=OBJECTIVE_MAX)
    # 与 DispatchRequest 同义：用户在输入框里选的档位要一路管到群里的执行，
    # 否则「我明明选了 strict」在确认之后就悄悄失效了。
    approval_level: str | None = None


class DispatchDecisionOut(BaseModel):
    """停在方案卡上的那次决策 —— 刷新后据此把卡重新摆出来。"""

    decision: str
    chosen_ids: list[str] = Field(default_factory=list)
    coordinator_id: str | None = None
    confidence: float = 0.0
    reason: str = ""
    llm_used: bool = False
    candidates: list[CandidateOut] = Field(default_factory=list)


class DispatchRunOut(BaseModel):
    id: str
    session_id: str
    objective: str
    state: str
    triage_decision_id: str | None = None
    actions: list[dict] = Field(default_factory=list)
    summary: str = ""
    error: str = ""
    budget_used: dict = Field(default_factory=dict)
    # 临时群聊关联
    workspace_id: str | None = None
    convert_prompted: bool = False
    # 建群方案（群名 / 目标 / 每人职责 / 将同步的上下文）。存量 run 没有，为 None。
    # 不跟 decision 走：确认之后 decision 就是 None 了，而建群成功卡在那之后才
    # 需要这份内容 —— 刷新一下页面卡还得能重建出来。
    group_plan: dict | None = None
    # 助手反问的那一句（仅 state == clarifying 时非空）。它在会话里已经是一条普通
    # 助手消息，这里带出来是给「这一轮停在哪」一个可判定的依据 —— 光看正文分不出
    # 是「问完了在等你」还是「答完了」。
    clarify_question: str = ""
    # 仅 state == awaiting_confirm 时非空
    decision: DispatchDecisionOut | None = None


def _run_out(
    run: DispatchRun, decision: DispatchDecisionOut | None = None,
) -> DispatchRunOut:
    return DispatchRunOut(
        id=run.id,
        session_id=run.session_id,
        objective=run.objective,
        state=run.state,
        triage_decision_id=run.triage_decision_id,
        actions=list(run.actions or []),
        summary=run.summary,
        error=run.error,
        budget_used=dict(run.budget_used or {}),
        workspace_id=run.workspace_id,
        convert_prompted=run.convert_prompted,
        group_plan=dict(run.group_plan) if run.group_plan else None,
        clarify_question=run.clarify_question or "",
        decision=decision,
    )


async def _decision_snapshot(
    db: AsyncSession, run: DispatchRun, current_user: User,
) -> DispatchDecisionOut | None:
    """重建方案卡的决策快照。非待确认状态返回 None。

    候选按 ``candidate_ids`` 重新加载而不是存快照：这样决策之后被收回权限、
    已下线的员工不会还留在卡上等着被点，点了才在 confirm 时报错。

    卡上另一半内容（建群方案）在 ``DispatchRunOut.group_plan`` 上，不在这里。
    """
    if run.state != DispatchState.awaiting_confirm or not run.triage_decision_id:
        return None
    decision = await db.get(TriageDecision, run.triage_decision_id)
    if decision is None:
        return None

    candidates = await matcher.load_candidates(
        db, current_user.id, list(decision.candidate_ids or []),
    )
    return DispatchDecisionOut(
        decision=decision.decision,
        chosen_ids=list(decision.chosen_ids or []),
        coordinator_id=decision.coordinator_id,
        confidence=decision.confidence,
        reason=decision.reason,
        llm_used=decision.llm_used,
        candidates=[CandidateOut(**c.to_dict()) for c in candidates],
    )


async def _load_run(
    db: AsyncSession, run_id: str, current_user: User,
) -> DispatchRun:
    run = (await db.execute(
        select(DispatchRun).where(
            DispatchRun.id == run_id, not_deleted(DispatchRun),
        )
    )).scalar_one_or_none()
    if run is None:
        raise NotFoundError("调度记录不存在", "errors.dispatch.run_not_found")
    if run.user_id != current_user.id:
        from app.services import workbench_service
        if not await workbench_service.session_accessible(
            db, current_user, run.session_id,
        ):
            raise ForbiddenError("无权操作该调度记录", "errors.dispatch.forbidden")
    return run


async def _ensure_dispatch_session(
    db: AsyncSession, current_user: User, session_id: str | None,
    objective: str,
) -> WorkbenchSession:
    """取或建承载本轮调度的任务会话。"""
    from app.services import workbench_service

    if session_id:
        session = await workbench_service.get_workbench_session_unscoped(
            db, session_id,
        )
        if session is None:
            raise NotFoundError("会话不存在", "errors.workbench.session_not_found")
        await workbench_service.ensure_session_accessible(
            db, current_user, session,
        )
        if session.kind != SessionKind.dispatch:
            raise BadRequestError(
                "该会话绑定了 AI 员工，请直接对话", "errors.dispatch.not_dispatch_session",
            )
        return session

    wb = await workbench_service.ensure_workbench(db, current_user)
    return await workbench_service.create_workbench_session(
        db, wb["workspace_id"], current_user.id,
        title=objective[:_TITLE_LIMIT], kind=SessionKind.dispatch,
    )


async def _load_attachments(
    db: AsyncSession, session: WorkbenchSession, file_ids: list[str],
) -> tuple[list, list[dict] | None]:
    """本轮附件的落库元信息 + 原始行。口径与 ``/chat`` 完全一致。

    只认属于本会话工作区的文件 —— 传别人的 file_id 进来查不到，静默忽略即可，
    没必要为一个附带字段把整轮调度顶回去。
    """
    if not file_ids:
        return [], None

    from app.models.workspace_file import WorkspaceFile

    rows = list((await db.execute(
        select(WorkspaceFile).where(
            WorkspaceFile.id.in_(file_ids),
            WorkspaceFile.workspace_id == session.workspace_id,
            WorkspaceFile.deleted_at.is_(None),
        )
    )).scalars().all())
    if not rows:
        return [], None
    return rows, [
        {
            "id": f.id, "name": f.original_name,
            "size": f.file_size, "content_type": f.content_type,
        }
        for f in rows
    ]


async def _attachments_prompt(rows: list) -> str:
    """附件给执行者看的那几行（名字 + 预签名 URL）。取不到 URL 的跳过。"""
    if not rows:
        return ""
    from app.services import storage_service

    text = ""
    for f in rows:
        try:
            url = await storage_service.get_presigned_url(f.storage_key, expires=3600)
            text += f"\n附件: {f.original_name} ({storage_service.to_public_url(url)})"
        except Exception:  # noqa: BLE001 — 少一个附件也要把活派出去
            logger.warning("dispatch: presigned URL for file %s failed", f.id)
    return text


@router.post("")
async def dispatch(
    data: DispatchRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """按用户描述的目标自动分派并执行，SSE 流式播报全过程。"""
    objective = data.objective.strip()
    if not objective:
        raise BadRequestError("请先描述要完成的任务", "errors.dispatch.empty_objective")

    # 会话在请求依赖的会话里建好：它要作为响应的一部分被前端立刻用上，
    # 不能等 SSE 生成器跑起来才存在。
    session = await _ensure_dispatch_session(
        db, current_user, data.session_id, objective,
    )
    session_id = session.id

    attachment_rows, attachments_meta = await _load_attachments(
        db, session, data.file_ids,
    )

    # 目标先落库再开流，口径与 /chat 一致：编排失败、断网、用户刷新，输入都不该丢。
    # 附件挂在这条用户消息上，建群那一路据此把文件带进群
    # （orchestrator._seed_group_brief 从会话消息里读 attachments）。
    from app.services import workspace_message_service as msg_service

    await msg_service.record_message(
        db,
        workspace_id=session.workspace_id,
        sender_type="user",
        sender_id=current_user.id,
        sender_name=current_user.name,
        content=objective,
        attachments=attachments_meta,
        conversation_id=session.conversation_id,
    )

    attachments_text = await _attachments_prompt(attachment_rows)
    approval_level = sanitize_approval_level(
        data.approval_level, where=f"dispatch session_id={session_id}",
    )

    async def stream():
        # SSE 生成器在请求依赖关闭后才跑完，必须用独立会话
        async with async_session_factory() as stream_db:
            own_session = await stream_db.get(WorkbenchSession, session_id)
            if own_session is None:
                return
            async for sse in orchestrator.start(
                stream_db, user=current_user,
                session=own_session, objective=objective,
                attachments_text=attachments_text,
                approval_level=approval_level,
            ):
                yield sse

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"X-Session-Id": session_id},
    )


@router.post("/{run_id}/confirm")
async def confirm_dispatch(
    run_id: str,
    data: DispatchConfirmRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """确认或否决建群方案。两条路都开 SSE —— 否决也要产出一段回复。

    ``approved=true`` 是常态：用户点了「建群并开始」，或什么都没点、前端的 30s
    倒计时替他点了（见 docs/任务交互流程整理-通用助手与群聊升级.md §4.3）。

    ``approved=false`` 对应卡上那句「先不建群，你继续帮我理一理」—— 用户要的是
    助手接着说，不是把任务取消掉，所以走 ``run_without_group`` 由通用助手自己做
    完这一轮。真要放弃整件事是另一件事，那条路上没有这个按钮。
    """
    run = await _load_run(db, run_id, current_user)
    if run.state != DispatchState.awaiting_confirm:
        raise BadRequestError("该调度不在待确认状态", "errors.dispatch.not_awaiting")

    if not data.approved:
        run_id_copy = run.id
        declined_level = sanitize_approval_level(
            data.approval_level, where=f"dispatch decline run_id={run_id_copy}",
        )

        async def self_stream():
            async with async_session_factory() as stream_db:
                own_run = await stream_db.get(DispatchRun, run_id_copy)
                if own_run is None:
                    return
                async for sse in orchestrator.run_without_group(
                    stream_db, user=current_user, run=own_run,
                    approval_level=declined_level,
                ):
                    yield sse

        return StreamingResponse(self_stream(), media_type="text/event-stream")

    target_ids = data.agent_ids or await _decision_targets(db, run)
    if not target_ids:
        raise BadRequestError("请先选择 AI 员工", "errors.dispatch.no_agents")
    target_ids = target_ids[:GROUP_MEMBER_MAX]

    # 用户可能改选了别人，且决策到确认之间权限可能已变，逐个复核
    await _ensure_all_conversable(db, current_user, target_ids)

    run_id_copy = run.id
    note = data.note.strip()
    approval_level = sanitize_approval_level(
        data.approval_level, where=f"dispatch confirm run_id={run_id_copy}",
    )

    async def stream():
        async with async_session_factory() as stream_db:
            own_run = await stream_db.get(DispatchRun, run_id_copy)
            if own_run is None:
                return
            async for sse in orchestrator.resume(
                stream_db, user=current_user,
                run=own_run, target_ids=target_ids, note=note,
                approval_level=approval_level,
            ):
                yield sse

    return StreamingResponse(stream(), media_type="text/event-stream")


@router.get("/{run_id}", response_model=ApiResponse[DispatchRunOut])
async def get_dispatch_run(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """拉一条编排的当前状态。刷新页面后据此决定是否还要显示确认门。"""
    run = await _load_run(db, run_id, current_user)
    snapshot = await _decision_snapshot(db, run, current_user)
    return ApiResponse(data=_run_out(run, snapshot))


@router.get("/sessions/{session_id}/runs", response_model=ApiResponse[list[DispatchRunOut]])
async def list_session_runs(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """列出一条任务会话里的全部编排，按时间正序 —— 会话内可以多轮分派。"""
    from app.services import workbench_service

    session = await workbench_service.get_workbench_session_unscoped(
        db, session_id,
    )
    if session is None:
        raise NotFoundError("会话不存在", "errors.workbench.session_not_found")
    await workbench_service.ensure_session_accessible(
        db, current_user, session,
    )

    runs = (await db.execute(
        select(DispatchRun).where(
            DispatchRun.session_id == session_id,
            not_deleted(DispatchRun),
        ).order_by(DispatchRun.created_at.asc())
    )).scalars().all()
    # 快照只对待确认的那条成立，其余 run 直接返回 None，不会多打 DB
    return ApiResponse(data=[
        _run_out(r, await _decision_snapshot(db, r, current_user))
        for r in runs
    ])


async def _decision_targets(db: AsyncSession, run: DispatchRun) -> list[str]:
    """确认门放行时的默认执行者 —— 决策留痕里的 chosen_ids。

    ``ask`` 决策本来就没给出人选，此时返回空，由调用方要求用户显式选人。
    """
    from app.models.triage_decision import TriageDecision

    if not run.triage_decision_id:
        return []
    decision = await db.get(TriageDecision, run.triage_decision_id)
    return list(decision.chosen_ids or []) if decision else []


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


@router.post("/{run_id}/hand-back", response_model=ApiResponse[DispatchRunOut])
async def hand_back_to_chat(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """群聊顶部的「退回单聊继续」：本轮群协作到此为止，用户回单聊接着办。

    **群保留不删**（已决策 §7-5）：它已经有首条消息与成员，删掉等于毁掉一段可
    回溯的记录。留下的群走「N 天无消息自动归档」的常规清理。

    不在这里替用户开新一轮：他回到单聊说的下一句话自然会开，那一轮由 planner
    重新判断由谁来做 —— 他完全可能是想换一批人，而不是要助手自己上。
    """
    run = await _load_run(db, run_id, current_user)
    if not run.workspace_id:
        raise BadRequestError(
            "该调度没有群聊，无需退回", "errors.dispatch.no_group",
        )
    if run.state == DispatchState.abandoned:
        # 幂等：用户连点两下、或两个标签页各点一次，第二次不该报错
        return ApiResponse(data=_run_out(run))

    await orchestrator.hand_back_to_chat(db, run)
    await db.refresh(run)
    return ApiResponse(data=_run_out(run), message="已退回单聊，群聊记录已保留")


@router.post("/{run_id}/workspace/convert", response_model=ApiResponse)
async def convert_temp_workspace(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """把群聊放回办公室列表（清掉 ``is_temporary`` 与归档标记）。

    **只剩存量与「找回归档群」两种用途**：调度建的群现在建出来就是正式群
    （见 ``orchestrator._create_group``），不再需要用户点一次「保存为群组」。
    库里还带 ``is_temporary`` 的是改造前留下的；``archived_at`` 则是被
    ``group_archive`` 收走后用户想再拿回来。

    因此这里是幂等的：本来就在列表里的群直接返回成功，而不是报「无需再次转正」
    —— 用户点这个按钮要的是「让它在列表里」，那个诉求已经满足了。
    """
    run = await _load_run(db, run_id, current_user)
    if not run.workspace_id:
        raise BadRequestError(
            "该调度未关联群聊，无法转正",
            "errors.dispatch.no_temp_workspace",
        )

    from app.models.workspace import Workspace

    ws = await db.get(Workspace, run.workspace_id)
    if ws is None or ws.deleted_at is not None:
        raise NotFoundError(
            "群聊不存在", "errors.dispatch.workspace_not_found",
        )

    ws.is_temporary = False
    ws.archived_at = None
    run.convert_prompted = True
    await db.commit()
    return ApiResponse(message="已保存为群组，可在办公室列表中查看")
