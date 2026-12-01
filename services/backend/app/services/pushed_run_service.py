"""引擎自发轮次（后台任务完成后的自动汇报）落成一条 AgentRun。

**为什么需要这条路**：DataAgent 把长任务丢进后台后会结束当前轮次，平台显示「已
完成」。后台任务跑完时引擎会**自己开一轮**把结果汇报出来（`cli/print.ts` 的
`drainCommandQueue` 把任务通知直接喂进 `ask()`）。这一轮不对应任何 `chat.request`，
过去 bridge 与后端两侧都把它整轮丢弃：用户永远等不到结果，那一轮烧掉的 token 也没
记进任何 run。

**怎么落地**：bridge 现造一个 ``push_id`` 并先发一帧 ``chat.push.begin`` 报备，后端
在这里按会话建 run，随后本轮的每一帧都照常带 ``replyTo=push_id`` 回来。除了报备那
一帧，两侧的收发路径与普通轮次完全一致——路由、审批、收尾、用量全部复用既有实现。

与 ``instance_schedule_service`` 是同一类东西（无用户输入也建 run），区别只在于
触发方在实例那一侧，平台是被动接收。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select

from app.core.deps import async_session_factory
from app.models.base import not_deleted
from app.models.workbench_session import WorkbenchSession

logger = logging.getLogger(__name__)

#: 自发轮次的正文上限，只用于 run 的 final_summary，与消息落库无关。
_SUMMARY_MAX = 200


async def handle_pushed_turn(
    instance_id: str, push_id: str, payload: dict[str, Any], stream,
) -> None:
    """消费一轮引擎自发的对话，落成 AgentRun + 一条 assistant 消息。

    *stream* 是调用方已经**同步**注册好的 :class:`AsyncChatStream`。注册必须发生在
    进这个协程之前：紧随报备帧之后的内容帧靠 ``_instance_streams`` 路由，晚一步就
    全成孤儿了。
    """
    from app.schemas.agent_event import RunTrigger, StopReason
    from app.services.agent_event_emitter import AgentEventEmitter
    from app.services.agent_run_registry import agent_run_registry
    from app.services.tunnel_stream_consumer import ChatFrameState, apply_chat_frame

    session_key = str(payload.get("session_key") or "")
    workspace_id = str(payload.get("workspace_id") or "")
    model = str(payload.get("model") or "") or "default"
    reason = str(payload.get("reason") or "background_task")

    session = await _load_session(session_key, workspace_id, instance_id)
    if session is None:
        # 会话对不上就没有落点。不回错误帧：这一轮平台压根没请求过，引擎那边也
        # 没有在等谁的回应；孤儿帧的 chat.cancel 会把它收住。
        logger.warning(
            "Tunnel: 自发轮次 %s 找不到匹配会话 (instance=%s session_key=%s)",
            push_id, instance_id, session_key,
        )
        return

    logger.info(
        "Tunnel: 自发轮次 %s 建 run (instance=%s session=%s reason=%s)",
        push_id, instance_id, session.id, reason,
    )

    async with async_session_factory() as emit_db:
        emitter = AgentEventEmitter(
            db=emit_db,
            session_id=session.id,
            user_id=session.user_id,
            instance_id=instance_id,
            model=model,
            # goal 留空：这一轮没有任何用户提问。前端 `composeItems` 对 goal 为空
            # 的 run 正好渲染成「没有用户气泡的独立回复」，与实际情况一致。
            goal="",
            trigger=RunTrigger.BACKGROUND_REPORT.value,
        )
        await emitter.start()
        # 审批必需：`decide_approval` 靠这条绑定找到该把结论投给哪个实例，
        # 拿不到就直接报「Run 已结束，无法审批」。自发轮次里照样会弹审批卡。
        agent_run_registry.bind_request(emitter.run_id, instance_id, push_id)

        state = ChatFrameState()
        try:
            async for chunk_msg in stream:
                outcome = await apply_chat_frame(emitter, chunk_msg, state)
                if outcome == "error":
                    await emitter.run_error(
                        state.error or "unknown",
                        input_tokens=state.input_tokens,
                        output_tokens=state.output_tokens,
                        cached_tokens=state.cached_tokens,
                        background_tasks=_as_dicts(state),
                    )
                    await _persist(session, instance_id, state, emitter.run_id)
                    return
                if outcome == "done":
                    break
        except Exception as e:  # noqa: BLE001
            # 消费自发轮次是 fire-and-forget 的后台任务，异常没有调用方接。
            # 不收尾的话这条 run 会永远留在 running，占着会话也污染统计。
            logger.warning("Tunnel: 自发轮次 %s 消费失败: %s", push_id, e, exc_info=True)
            await emitter.run_error(f"pushed stream failed: {e}")
            await _persist(session, instance_id, state, emitter.run_id)
            return

        await emitter.run_completed(
            input_tokens=state.input_tokens,
            output_tokens=state.output_tokens or len(state.full_response),
            cached_tokens=state.cached_tokens,
            final_summary=state.full_response[:_SUMMARY_MAX] or None,
            stop_reason=StopReason.END_TURN,
            background_tasks=_as_dicts(state),
        )

    await _persist(session, instance_id, state, emitter.run_id)


def _as_dicts(state) -> list[dict] | None:
    if state.background_tasks is None:
        return None
    return [task.as_dict() for task in state.background_tasks]


async def _persist(session, instance_id: str, state, run_id: str) -> None:
    """落 assistant 消息。

    ``allow_empty``：纯工具轮（比如汇报里只做了一次文件整理）正文为空，但那一轮的
    工具调用要靠 message.run_id 才能在刷新后回放出来。
    """
    from app.services import workbench_service

    await workbench_service.persist_agent_reply(
        workspace_id=session.workspace_id,
        conversation_id=session.conversation_id,
        instance_id=instance_id,
        content=state.full_response,
        run_id=run_id,
        session_id=session.id,
        allow_empty=True,
    )


async def _load_session(
    session_key: str, workspace_id: str, instance_id: str,
) -> WorkbenchSession | None:
    """按 bridge 报上来的坐标找会话，并核对它确实属于这个实例。

    三重校验不是多余的：``push_id`` 是实例自己造的，这条帧上的 workspace / session
    也来自实例。不核对的话，一个被攻破或有 bug 的实例就能往任意会话里写消息。
    """
    if not session_key:
        return None
    async with async_session_factory() as db:
        session = (await db.execute(
            select(WorkbenchSession).where(
                WorkbenchSession.id == session_key,
                not_deleted(WorkbenchSession),
            )
        )).scalar_one_or_none()
    if session is None:
        return None
    if workspace_id and session.workspace_id != workspace_id:
        return None
    if session.instance_id != instance_id:
        return None
    return session
