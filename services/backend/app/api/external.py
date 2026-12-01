"""External API — Dify-style endpoints for calling agents via API Key.

All endpoints under ``/api/v1/external`` authenticate via
``Authorization: Bearer staffos-{hex}`` instead of JWT.  The key resolves to an
:class:`Instance`, and conversations are stored as :class:`WorkbenchSession`
with ``kind=external``.

对外的线上格式是 Dify 那一套（``message`` / ``agent_thought`` / ``tool_called``
…），平台内部照样按 ``AgentRun`` + ``agent_run_events`` 记账：同一批隧道帧过两条
路——``_map_chunk_to_sse`` 管对外，``apply_chat_frame`` 管对内。少了对内那条，
外部调用就成了一条没有用量、没有运行记录、预算门禁永远为 0 的暗账。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.api_key_auth import (
    ApiKeyContext,
    get_api_key_context,
    get_instance_from_api_key,
)
from app.core.deps import async_session_factory, get_db
from app.models.conversation import Conversation
from app.models.instance import Instance
from app.models.workbench_session import SessionKind, WorkbenchSession
from app.models.workspace_message import WorkspaceMessage
from app.schemas.agent_event import RunTrigger
from app.services import external_idempotency, workbench_service
from app.services.agent_event_emitter import AgentEventEmitter
from app.services.agent_run_registry import agent_run_registry
from app.services.run_stream_hub import RunStreamHub, spawn_pump
from app.services.tunnel import tunnel_adapter
from app.services.tunnel.adapter import STREAM_HEARTBEAT, sanitize_approval_level
from app.services.tunnel.protocol import TunnelMessageType
from app.services.tunnel_stream_consumer import (
    APPROVAL_ANSWER_MAX_CHARS,
    APPROVAL_ANSWERS_MAX_ITEMS,
    ChatFrameState,
    apply_chat_frame,
    approval_expires_at,
)

logger = logging.getLogger(__name__)

router = APIRouter()


# ── Request / Response Schemas ───────────────────────────


class ChatMessageRequest(BaseModel):
    query: str = Field(..., description="用户消息内容")
    user: str = Field(..., description="终端用户标识（由调用方提供）")
    conversation_id: str = Field("", description="会话 ID，空则新建会话")
    response_mode: Literal["streaming", "blocking"] = Field(
        "streaming", description="响应模式：streaming（SSE）或 blocking",
    )
    inputs: dict[str, Any] | None = Field(
        None, description="额外上下文变量，会追加到 system prompt",
    )
    # 无人值守的集成没人守在屏幕前点「同意」。声明档位让引擎自己裁决，
    # 比让它阻塞 600 秒等超时强。非法值丢弃（回落到 agent 默认，方向偏严）。
    approval_level: str | None = Field(
        None, description="工具审批档位：off / smart / strict，缺省用智能体自身配置",
    )


class ChatMessageResponse(BaseModel):
    """Blocking 模式的响应体。"""
    message_id: str
    conversation_id: str
    answer: str
    created_at: int  # unix timestamp


class ConversationItem(BaseModel):
    id: str
    name: str
    created_at: int
    updated_at: int


class ConversationListResponse(BaseModel):
    data: list[ConversationItem]
    has_more: bool


class MessageItem(BaseModel):
    id: str
    role: str
    content: str
    created_at: int


class MessageListResponse(BaseModel):
    data: list[MessageItem]
    has_more: bool


class StopResponse(BaseModel):
    result: str


class ApprovalDecisionRequest(BaseModel):
    decision: Literal["approve", "deny"]
    # 仅批准时有意义：exact 只放行本次原文，similar 记录泛化规则（同类不再询问）。
    scope: Literal["exact", "similar"] | None = None
    # 交互型工具（AskUserQuestion）的作答，问题 → 答案。入参原文由 bridge 缓存，
    # 调用方改不了，只能交答案。
    answers: dict[str, str] | None = None


# ── Helpers ──────────────────────────────────────────────


@dataclass(frozen=True)
class _RunContext:
    """一轮外部调用的会话坐标快照。

    流式那一轮由后台泵驱动，活得比 HTTP 请求久：请求那份 db 一关，``session`` /
    ``instance`` 两个 ORM 实体就 expire，再读属性是 MissingGreenlet。整轮要用到
    的字段先取成普通值带走。
    """

    session_id: str
    workspace_id: str
    conversation_id: str | None
    user_id: str
    instance_id: str
    instance_name: str
    model: str
    goal: str
    #: 本轮占住的幂等键记录。None = 调用方没带 Idempotency-Key。
    idempotency_id: str | None = None


def _external_user_title(external_user: str) -> str:
    """Build a session title that includes the external user identifier."""
    return f"API: {external_user}"


async def _get_or_create_external_session(
    db: AsyncSession,
    instance: Instance,
    conversation_id: str,
    external_user: str,
) -> WorkbenchSession:
    """Load an existing external session or create a new one."""
    if conversation_id:
        result = await db.execute(
            select(WorkbenchSession).where(
                WorkbenchSession.id == conversation_id,
                WorkbenchSession.instance_id == instance.id,
                WorkbenchSession.kind == SessionKind.external,
                WorkbenchSession.deleted_at.is_(None),
            )
        )
        session = result.scalar_one_or_none()
        if session is None:
            from app.core.exceptions import NotFoundError
            raise NotFoundError(
                "会话不存在", "errors.external.conversation_not_found",
            )
        return session

    # Create new session
    if not instance.workspace_id:
        from app.core.exceptions import BadRequestError
        raise BadRequestError(
            "该智能体未关联工作空间，无法通过 API 访问。"
            "请在工作台中为该智能体分配工作空间。",
            "errors.external.instance_no_workspace",
        )

    title = _external_user_title(external_user)
    conv = Conversation(
        workspace_id=instance.workspace_id,
        name=title,
        is_blackboard_group=False,
        member_node_ids=[],
        member_hash=uuid.uuid4().hex[:16],
    )
    db.add(conv)
    await db.flush()

    # 钉住此刻的配置版本。外部 API 是最典型的无人值守场景，出了问题「当时它是
    # 什么配置」往往是唯一的线索。best-effort：记不上不该拦住对话。
    from app.services import agent_config_version as config_version_service

    config_row = await config_version_service.ensure_current_version_safe(db, instance)

    session = WorkbenchSession(
        workspace_id=instance.workspace_id,
        user_id=instance.created_by,
        title=title,
        status="active",
        kind=SessionKind.external,
        conversation_id=conv.id,
        instance_id=instance.id,
        agent_config_version=config_row.version if config_row else None,
    )
    db.add(session)
    await db.flush()
    await db.commit()
    return session


def _build_system_prompt(instance: Instance, inputs: dict[str, Any] | None) -> str:
    """Build the system prompt for the external API call."""
    prompt = (
        "你是用户通过外部 API 调用的 AI 助手。"
        "请根据用户的指令提供准确、有用的帮助。"
    )
    if inputs:
        context_lines = [f"{k}: {v}" for k, v in inputs.items() if v is not None]
        if context_lines:
            prompt += "\n\n附加上下文：\n" + "\n".join(context_lines)
    return prompt


def _sse_event(event: str, data: dict) -> str:
    """Format a single SSE event string."""
    payload = {"event": event, **data}
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _map_chunk_to_sse(
    chunk_msg, task_id: str, message_id: str,
) -> str | None:
    """Map a tunnel message to a Dify-style SSE event string.

    Returns ``None`` for messages that should be silently skipped
    (e.g. tool deltas). 心跳不走这里——它不是引擎发的帧，由消费循环直接吐
    ``: ping`` 并跳过，免得同一件事在两处各判一次。
    """
    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_CHUNK:
        content = chunk_msg.payload.get("content", "")
        if not content:
            return None
        return _sse_event("message", {
            "task_id": task_id,
            "message_id": message_id,
            "answer": content,
        })

    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_THINKING:
        thought = chunk_msg.payload.get("content", "")
        if not thought:
            return None
        return _sse_event("agent_thought", {
            "task_id": task_id,
            "thought": thought,
        })

    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_TOOL:
        return _sse_event("tool_called", {
            "task_id": task_id,
            "tool": chunk_msg.payload.get("name", ""),
            "call_id": str(chunk_msg.payload.get("call_id", "")),
            "arguments": chunk_msg.payload.get("arguments"),
        })

    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_TOOL_RESULT:
        return _sse_event("tool_result", {
            "task_id": task_id,
            "call_id": str(chunk_msg.payload.get("call_id", "")),
            "result": chunk_msg.payload.get("result"),
            "ok": chunk_msg.payload.get("ok", True),
        })

    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_APPROVAL:
        # 引擎此刻卡在这里等人拍板。不吐给调用方的话，它只会看到一段莫名其妙的
        # 静默，然后是超时后的收尾——完全不知道自己本可以回一条 approve。
        p = chunk_msg.payload
        request_id = str(p.get("request_id") or "")
        if not request_id:
            return None
        status = str(p.get("status") or "")
        if status:
            return _sse_event("approval_resolved", {
                "task_id": task_id,
                "request_id": request_id,
                "status": status,
                "scope": p.get("scope") or None,
            })
        expires_at = approval_expires_at(p)
        return _sse_event("approval_required", {
            "task_id": task_id,
            "request_id": request_id,
            "tool": str(p.get("tool_name") or "tool"),
            "severity": str(p.get("severity") or "MEDIUM"),
            "summary": str(p.get("summary") or ""),
            "params_text": p.get("params_text") or None,
            "expires_at": expires_at.isoformat() if expires_at else None,
        })

    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_DONE:
        return None  # handled by caller after stream ends

    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_ERROR:
        error_msg = str(chunk_msg.payload.get("error", "unknown_error"))[:256]
        return _sse_event("error", {
            "task_id": task_id,
            "code": chunk_msg.payload.get("error_type", "internal_error"),
            "message": error_msg,
        })

    return None


# ── Endpoints ────────────────────────────────────────────


@router.post("/chat-messages")
async def chat_messages(
    data: ChatMessageRequest,
    key_ctx: ApiKeyContext = Depends(get_api_key_context),
    db: AsyncSession = Depends(get_db),
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    """发送消息到智能体，返回流式（SSE）或阻塞响应。

    带 ``Idempotency-Key`` 头时同一个键只真的跑一轮：重放命中已完成的键直接回放上
    一次的回复（响应带 ``Idempotent-Replay: true``），上一次还在跑则 409。集成方的
    重试是常态——网关 502、连接超时、调度器重投——没有这道闸，每一次都会真扣一轮
    token、真发一次外部动作。
    """
    instance = key_ctx.instance

    # 幂等抢占放在最前面：会话创建、用户消息落库都是副作用，重复调用不该先制造
    # 出这些再被拒。
    reservation = None
    if idempotency_key:
        reservation = await external_idempotency.reserve(
            api_key_id=key_ctx.api_key_id,
            external_user=data.user,
            raw_key=idempotency_key,
            request_hash=external_idempotency.request_fingerprint(
                data.query, data.conversation_id,
            ),
        )
        if reservation.replay is not None:
            return _replay_response(reservation.replay, data.response_mode)
    idempotency_id = reservation.record_id if reservation is not None else None

    try:
        return await _dispatch_turn(data, instance, db, idempotency_id)
    except Exception:
        # 这一轮没起来（预算拦下、实例掉线、隧道发不出去）。占位必须释放，
        # 否则调用方重试会一直撞在自己上一次的失败上。run 起来之后的失败由
        # _finalize_run 负责释放。
        await external_idempotency.release(idempotency_id)
        raise


async def _dispatch_turn(
    data: ChatMessageRequest,
    instance: Instance,
    db: AsyncSession,
    idempotency_id: str | None,
):
    """一轮外部调用的正常路径。幂等占位由调用方管，这里只管跑。"""
    # Resolve or create session
    session = await _get_or_create_external_session(
        db, instance, data.conversation_id, data.user,
    )
    session_id = session.id
    instance_id = instance.id

    # 预算门禁：外部 API 复用同一条会话反复对话，是无人值守场景里最容易跑飞的
    # 一条。超限返 409，调高预算后同一个请求就能通过。
    from app.services import session_budget

    await session_budget.ensure_session_budget(db, session)

    # Check tunnel connectivity
    if instance_id not in tunnel_adapter.connected_instances:
        from app.core.exceptions import BadRequestError
        raise BadRequestError(
            "智能体实例未连接，请稍后重试或检查实例状态",
            "errors.external.instance_not_connected",
        )

    # Record user message
    from app.services import workspace_message_service as msg_service
    await msg_service.record_message(
        db,
        workspace_id=session.workspace_id,
        sender_type="user",
        sender_id=instance.created_by,
        sender_name=data.user,
        content=data.query,
        conversation_id=session.conversation_id,
    )

    # Build messages for tunnel
    system_prompt = _build_system_prompt(instance, data.inputs)
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": data.query},
    ]

    # Bump session message count
    await db.execute(
        update(WorkbenchSession)
        .where(WorkbenchSession.id == session_id)
        .values(
            message_count=WorkbenchSession.message_count + 1,
            last_message_at=datetime.now(timezone.utc),
            last_message_preview=data.query[:100],
        )
    )
    await db.commit()

    # 这一轮的会话坐标。ORM 实体不带进消费循环，理由见 _RunContext。
    ctx = _RunContext(
        session_id=session_id,
        workspace_id=session.workspace_id,
        conversation_id=session.conversation_id,
        user_id=session.user_id,
        instance_id=instance_id,
        instance_name=instance.name,
        model=session.model_override or "default",
        goal=data.query,
        idempotency_id=idempotency_id,
    )

    # 非法档位一律丢弃而不是报错（口径见 sanitize_approval_level）。
    approval_level = sanitize_approval_level(
        data.approval_level, where=f"external chat session_id={session_id}",
    )

    # Send through tunnel
    chat_stream = await tunnel_adapter.send_chat_request(
        instance_id, messages,
        workspace_id=session.workspace_id,
        stream=True,
        session_key=session_id,
        heartbeat=True,
        approval_level=approval_level,
    )
    task_id = chat_stream.request_id
    reply_message_id = str(uuid.uuid4())

    if data.response_mode == "blocking":
        return await _blocking_response(chat_stream, ctx, task_id, reply_message_id)

    # 流式这一轮交给后台泵驱动，HTTP 只是它的订阅者：调用方断开连接、网络抖动
    # 都只掉一个订阅者，引擎照常跑完、事件照常落库、用量照常记账。直接把生成器
    # 交给 StreamingResponse 的话，调用方一断开生成器就被 cancel，整轮报废——
    # 无人值守的集成尤其经不起这个（见 run_stream_hub 模块注释）。
    hub = RunStreamHub()
    spawn_pump(
        _streaming_response(chat_stream, ctx, task_id, reply_message_id),
        hub,
        label=f"external session={session_id}",
    )
    return StreamingResponse(
        hub.subscribe(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


def _replay_response(replay: external_idempotency.Replay, response_mode: str):
    """回放一次已完成的调用。不碰引擎，也不再落新的消息与 run。

    形状跟着本次请求的 ``response_mode`` 走：调用方重试时多半用的是同一套解析代码，
    回放却换个形状只会让它当场解不开。
    """
    headers = {"Idempotent-Replay": "true"}
    if response_mode == "blocking":
        return JSONResponse(
            content={
                "message_id": replay.message_id,
                "conversation_id": replay.session_id,
                "answer": replay.answer,
                "created_at": int(time.time()),
            },
            headers=headers,
        )

    async def _stream():
        # 一次性吐完，不假装重放当时的分片节奏——那既做不到也没有意义。
        if replay.answer:
            yield _sse_event("message", {
                "task_id": "",
                "message_id": replay.message_id,
                "answer": replay.answer,
            })
        yield _sse_event("message_end", {
            "task_id": "",
            "message_id": replay.message_id,
            "conversation_id": replay.session_id,
        })

    return StreamingResponse(
        _stream(), media_type="text/event-stream",
        headers={**headers, "Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _new_emitter(db: AsyncSession, ctx: _RunContext) -> AgentEventEmitter:
    """建这一轮的 emitter。``trigger=external`` 是这条链路与工作台唯一的差别。"""
    return AgentEventEmitter(
        db=db,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        instance_id=ctx.instance_id,
        model=ctx.model,
        goal=ctx.goal,
        trigger=RunTrigger.EXTERNAL.value,
    )


def _background_tasks_payload(state: ChatFrameState) -> list[dict] | None:
    """收尾帧带回来的后台任务。``None`` = 这个引擎没上报，与「空列表」不是一回事。"""
    if state.background_tasks is None:
        return None
    return [task.as_dict() for task in state.background_tasks]


async def _finalize_run(emitter: AgentEventEmitter, ctx: _RunContext,
                        state: ChatFrameState, failure: str | None,
                        message_id: str) -> None:
    """落回复 + 收尾 run + 结掉幂等键。三件事共用一个出口，免得各记各的账。"""
    await _persist_reply(ctx, state.full_response, emitter.run_id)
    if failure is not None:
        # 失败要释放占位：这一轮什么也没交付，调用方重试应该真的重跑一次。
        await external_idempotency.release(ctx.idempotency_id)
        # 用量跟着失败一起记：失败的轮次一样烧了 token，不记的话反复失败就能
        # 绕过预算上限，而那恰恰是最该被拦下的跑法。
        await emitter.run_error(
            failure,
            input_tokens=state.input_tokens,
            output_tokens=state.output_tokens,
            cached_tokens=state.cached_tokens,
            background_tasks=_background_tasks_payload(state),
        )
        return
    await emitter.run_completed(
        input_tokens=state.input_tokens,
        # 引擎不报用量时按字符数兜底，与工作台单聊同口径：留个非零数，
        # 否则挂了预算的会话在这类引擎上永远撞不到上限。
        output_tokens=state.output_tokens or len(state.full_response),
        cached_tokens=state.cached_tokens,
        final_summary=state.full_response[:200] if state.full_response else None,
        background_tasks=_background_tasks_payload(state),
    )
    await external_idempotency.complete(
        ctx.idempotency_id, message_id=message_id, answer=state.full_response,
    )


async def _streaming_response(
    chat_stream, ctx: _RunContext, task_id: str, message_id: str,
):
    """Generate SSE events from tunnel stream.

    每一帧走两条路：``_map_chunk_to_sse`` 产出调用方要的 Dify 事件，
    ``apply_chat_frame`` 把同一帧翻成平台事件落进 ``agent_run_events`` 并累计
    用量。后者是工作台、定时任务、编排共用的那一份翻译，别在这里另写。
    """
    async with async_session_factory() as emit_db:
        emitter = _new_emitter(emit_db, ctx)
        # start() 返回的是平台格式的 SSE，这条流对外是 Dify 形状，丢掉即可——
        # 事件本身已经落库，调用方断线后可由 /runs/{id}/events 回放。
        await emitter.start()
        # 绑上隧道请求，/runs/{id}/abort 才能把 CHAT_CANCEL 送到引擎那头。
        agent_run_registry.bind_request(emitter.run_id, ctx.instance_id, task_id)
        await external_idempotency.bind_run(
            ctx.idempotency_id, run_id=emitter.run_id, session_id=ctx.session_id,
        )
        cancel_event = agent_run_registry.cancel_event(emitter.run_id)

        state = ChatFrameState()
        failure: str | None = None
        try:
            async for chunk_msg in chat_stream:
                if chunk_msg.type == STREAM_HEARTBEAT:
                    # 隧道静默期的保活帧。不是引擎发的，不进 run 事件。
                    yield ": ping\n\n"
                    continue
                # /runs/{id}/abort 只置这个事件（外加往引擎送 CHAT_CANCEL），
                # 得由这里认出来把 run 标成 aborted。不认的话引擎收手后回的那帧
                # done 会把它记成正常完成，事后分不出这一轮是被人叫停的。
                if cancel_event is not None and cancel_event.is_set():
                    await _persist_reply(ctx, state.full_response, emitter.run_id)
                    await emitter.run_aborted()
                    # 被叫停的这一轮不算数，键让出来。
                    await external_idempotency.release(ctx.idempotency_id)
                    return
                sse = _map_chunk_to_sse(chunk_msg, task_id, message_id)
                outcome = await apply_chat_frame(emitter, chunk_msg, state)
                if sse is not None:
                    yield sse
                if outcome == "error":
                    failure = state.error or "unknown_error"
                    break
                if outcome == "done":
                    break
        except asyncio.CancelledError:
            # 泵被取消：进程关闭，或 /runs/{id}/abort。调用方断开 SSE **走不到
            # 这里**——它只是 hub 的订阅者，断一个订阅者不碰泵。
            await workbench_service.settle_cancelled_run(
                emitter=emitter,
                workspace_id=ctx.workspace_id,
                conversation_id=ctx.conversation_id,
                instance_id=ctx.instance_id,
                content=state.full_response,
                session_id=ctx.session_id,
                sender_name=ctx.instance_name,
            )
            # 进程关闭或被 abort：这一轮不会有结果，键让出来。
            await external_idempotency.release(ctx.idempotency_id)
            raise
        except Exception as e:
            logger.error("External API streaming error: %s", e, exc_info=True)
            yield _sse_event("error", {
                "task_id": task_id,
                "code": "internal_error",
                "message": str(e)[:256],
            })
            await _finalize_run(emitter, ctx, state, f"stream failed: {e}", message_id)
            return
        finally:
            # 消费循环怎么退出都要撤掉隧道那头的流注册。正常收尾时流早已自行
            # 注销，这里空转；异常与取消路径靠它兜住。
            await chat_stream.aclose()

        await _finalize_run(emitter, ctx, state, failure, message_id)

        # message_end 照发：出错时调用方已经先收到一条 error 事件，这里只是收流，
        # 与本次改造前的线上行为一致。
        yield _sse_event("message_end", {
            "task_id": task_id,
            "message_id": message_id,
            "conversation_id": ctx.session_id,
        })


async def _blocking_response(
    chat_stream, ctx: _RunContext, task_id: str, message_id: str,
) -> dict:
    """Collect all chunks and return a single JSON response."""
    async with async_session_factory() as emit_db:
        emitter = _new_emitter(emit_db, ctx)
        await emitter.start()
        agent_run_registry.bind_request(emitter.run_id, ctx.instance_id, task_id)
        await external_idempotency.bind_run(
            ctx.idempotency_id, run_id=emitter.run_id, session_id=ctx.session_id,
        )

        state = ChatFrameState()
        failure: str | None = None
        try:
            async for chunk_msg in chat_stream:
                if chunk_msg.type == STREAM_HEARTBEAT:
                    continue
                outcome = await apply_chat_frame(emitter, chunk_msg, state)
                if outcome == "error":
                    failure = state.error or "unknown_error"
                    break
                if outcome == "done":
                    break
        except asyncio.CancelledError:
            await workbench_service.settle_cancelled_run(
                emitter=emitter,
                workspace_id=ctx.workspace_id,
                conversation_id=ctx.conversation_id,
                instance_id=ctx.instance_id,
                content=state.full_response,
                session_id=ctx.session_id,
                sender_name=ctx.instance_name,
            )
            # 进程关闭或被 abort：这一轮不会有结果，键让出来。
            await external_idempotency.release(ctx.idempotency_id)
            raise
        except Exception as e:
            await _finalize_run(emitter, ctx, state, f"stream failed: {e}", message_id)
            raise
        finally:
            await chat_stream.aclose()

        await _finalize_run(emitter, ctx, state, failure, message_id)

        if failure is not None:
            from app.core.exceptions import AppException
            raise AppException(
                code=50000, message=failure[:256], status_code=500,
                message_key="errors.external.agent_error",
            )

        return {
            "message_id": message_id,
            "conversation_id": ctx.session_id,
            "answer": state.full_response,
            "created_at": int(time.time()),
        }


async def _persist_reply(ctx: _RunContext, content: str, run_id: str) -> None:
    """落 agent 回复并把 run_id 挂上去。

    走 ``workbench_service`` 那一份而不是自己拼：正文为空时仍要写一条空消息挂住
    ``run_id``（纯工具执行、中途中断都会命中），否则这一轮的工具与思考事件在历史
    里反查不到；NO_REPLY 一律不落。
    """
    await workbench_service.persist_agent_reply(
        workspace_id=ctx.workspace_id,
        conversation_id=ctx.conversation_id,
        instance_id=ctx.instance_id,
        content=content,
        run_id=run_id,
        session_id=ctx.session_id,
        allow_empty=True,
        sender_name=ctx.instance_name,
    )


@router.post("/chat-messages/{task_id}/stop")
async def stop_chat(
    task_id: str,
    instance: Instance = Depends(get_instance_from_api_key),
):
    """停止正在生成的回复。"""
    cancelled = await tunnel_adapter.send_chat_cancel(instance.id, task_id)
    if not cancelled:
        from app.core.exceptions import NotFoundError
        raise NotFoundError(
            "实例未连接或任务不存在", "errors.external.task_not_found",
        )
    return {"result": "success"}


@router.post("/approvals/{request_id}")
async def decide_approval(
    request_id: str,
    body: ApprovalDecisionRequest,
    instance: Instance = Depends(get_instance_from_api_key),
):
    """回一条工具审批：引擎正阻塞等着它。

    决定直接经隧道送到引擎的审批服务，不走对话通道——那会排在它要解开的那条请求
    后面。结论会以 ``approval_resolved`` 事件从原来那条 SSE 流回来，这里不重复发。

    ``request_id`` 从 ``approval_required`` 事件里取。审批不带会话维度：Key 解析出
    的实例就是作用域，跨实例的 request_id 在引擎侧找不到对应的等待者。
    """
    answers = body.answers if body.decision == "approve" else None
    if answers is not None:
        if len(answers) > APPROVAL_ANSWERS_MAX_ITEMS or any(
            len(answer) > APPROVAL_ANSWER_MAX_CHARS for answer in answers.values()
        ):
            from app.core.exceptions import BadRequestError
            raise BadRequestError(
                "审批作答超出长度限制", "errors.external.approval_answers_too_large",
            )
        answers = {q: a for q, a in answers.items() if q.strip() and a.strip()} or None
    # 拒绝就是不执行这次调用，没有范围也没有答案可交。
    scope = body.scope if body.decision == "approve" else None

    sent = await tunnel_adapter.send_approval_decision(
        instance.id, request_id, body.decision, scope, answers,
    )
    if not sent:
        from app.core.exceptions import BadRequestError
        raise BadRequestError(
            "智能体实例未连接，审批未送达",
            "errors.external.approval_not_delivered",
        )
    logger.info(
        "external approval decided: instance_id=%s request_id=%s decision=%s scope=%s",
        instance.id, request_id, body.decision, scope or "-",
    )
    return {"result": "success"}


@router.get("/conversations")
async def list_conversations(
    user: str = Query("", description="按外部用户标识过滤"),
    limit: int = Query(20, ge=1, le=100),
    cursor: str = Query("", description="分页游标（上一页最后一条的 id）"),
    instance: Instance = Depends(get_instance_from_api_key),
    db: AsyncSession = Depends(get_db),
) -> ConversationListResponse:
    """列出当前实例的外部 API 会话。"""
    stmt = (
        select(WorkbenchSession)
        .where(
            WorkbenchSession.instance_id == instance.id,
            WorkbenchSession.kind == SessionKind.external,
            WorkbenchSession.deleted_at.is_(None),
        )
        .order_by(WorkbenchSession.created_at.desc())
        .limit(limit + 1)
    )
    if user:
        stmt = stmt.where(
            WorkbenchSession.title == _external_user_title(user)
        )
    if cursor:
        stmt = stmt.where(WorkbenchSession.id < cursor)

    result = await db.execute(stmt)
    sessions = list(result.scalars().all())
    has_more = len(sessions) > limit
    if has_more:
        sessions = sessions[:limit]

    return ConversationListResponse(
        data=[
            ConversationItem(
                id=s.id,
                name=s.title,
                created_at=int(s.created_at.timestamp()),
                updated_at=int(s.updated_at.timestamp()),
            )
            for s in sessions
        ],
        has_more=has_more,
    )


@router.get("/messages")
async def list_messages(
    conversation_id: str = Query(..., description="会话 ID"),
    limit: int = Query(20, ge=1, le=100),
    cursor: str = Query("", description="分页游标"),
    instance: Instance = Depends(get_instance_from_api_key),
    db: AsyncSession = Depends(get_db),
) -> MessageListResponse:
    """获取会话的消息历史。"""
    # Verify the conversation belongs to this instance
    result = await db.execute(
        select(WorkbenchSession).where(
            WorkbenchSession.id == conversation_id,
            WorkbenchSession.instance_id == instance.id,
            WorkbenchSession.kind == SessionKind.external,
            WorkbenchSession.deleted_at.is_(None),
        )
    )
    session = result.scalar_one_or_none()
    if session is None:
        from app.core.exceptions import NotFoundError
        raise NotFoundError(
            "会话不存在", "errors.external.conversation_not_found",
        )

    stmt = (
        select(WorkspaceMessage)
        .where(
            WorkspaceMessage.conversation_id == session.conversation_id,
            WorkspaceMessage.deleted_at.is_(None),
        )
        .order_by(WorkspaceMessage.created_at.desc())
        .limit(limit + 1)
    )
    if cursor:
        stmt = stmt.where(WorkspaceMessage.id < cursor)

    result = await db.execute(stmt)
    messages = list(result.scalars().all())
    has_more = len(messages) > limit
    if has_more:
        messages = messages[:limit]

    # Reverse to chronological order
    messages.reverse()

    return MessageListResponse(
        data=[
            MessageItem(
                id=m.id,
                role="user" if m.sender_type == "user" else "assistant",
                content=m.content or "",
                created_at=int(m.created_at.timestamp()),
            )
            for m in messages
        ],
        has_more=has_more,
    )


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: str,
    instance: Instance = Depends(get_instance_from_api_key),
    db: AsyncSession = Depends(get_db),
):
    """删除（软删除）一个外部 API 会话。"""
    result = await db.execute(
        select(WorkbenchSession).where(
            WorkbenchSession.id == conversation_id,
            WorkbenchSession.instance_id == instance.id,
            WorkbenchSession.kind == SessionKind.external,
            WorkbenchSession.deleted_at.is_(None),
        )
    )
    session = result.scalar_one_or_none()
    if session is None:
        from app.core.exceptions import NotFoundError
        raise NotFoundError(
            "会话不存在", "errors.external.conversation_not_found",
        )

    session.soft_delete()
    await db.commit()
    return {"result": "success"}
