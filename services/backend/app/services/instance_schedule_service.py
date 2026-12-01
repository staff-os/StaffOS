"""Instance scheduled-task execution.

Drives a workbench session against the target instance so the auto-triggered run
is visible in /agentos (events land in agent_run_events via AgentEventEmitter).
Called by InstanceScheduleRunner (cron/once) and the manual "run now" endpoint.
"""

import asyncio
import contextvars
import logging
import re
from datetime import datetime, timezone

from sqlalchemy import select

from app.core.deps import async_session_factory
from app.models.base import not_deleted
from app.models.instance import Instance
from app.models.instance_schedule import InstanceSchedule
from app.models.instance_schedule_run import InstanceScheduleRun
from app.models.user import User
from app.services import session_budget, webhook_delivery

logger = logging.getLogger(__name__)

# 进程内并发防重：runner 轮询与手动触发共用，保证同一任务不会并行执行两次。
_RUNNING: set[str] = set()

_WAIT_CONNECT_TIMEOUT = 120.0
_ERROR_MAX_LEN = 500
_PAUSED_REASON_MAX_LEN = 200

# 当前这次触发对应的 InstanceScheduleRun 行 id。
#
# 用 ContextVar 而不是往下传参数：``_run_inner`` 有八处 ``_mark_failure`` 调用点
# 散在一个四百行的函数里，逐个加参数漏一个就是一条历史记录悄悄丢了。每次触发都
# 跑在自己的 asyncio task 里，ContextVar 天然按任务隔离，不会串。
_CURRENT_RUN_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "instance_schedule_run_id", default=None,
)

# 失败处置：计入失败数 / 只记录 / 自动暂停。
_ACTION_COUNT = "count"
_ACTION_RECORD = "record"
_ACTION_PAUSE = "pause"

# 限流类错误的特征。命中就只记录，不涨 consecutive_failures —— 那个数字在界面上
# 说的是「这个任务在坏掉」，而被上游限流说明它没坏，是我们暂时挤不进去。
_RATE_LIMIT_RE = re.compile(
    r"429|rate[ _-]?limit|too many requests|quota|限流|请求过于频繁",
    re.IGNORECASE,
)


def is_running(schedule_id: str) -> bool:
    return schedule_id in _RUNNING


def _classify_failure(status: str, error: str) -> tuple[str, str]:
    """把一次失败归类，返回 ``(error_type, action)``。

    分级的意义在于**同一个 status='failed' 底下藏着性质完全不同的事**：上游限流
    是暂时的、实例被删了是永久的，两者都往失败计数里加毫无信息量。

    - ``resource_gone``：引用的实例或创建者已不存在 —— 这个任务永远不可能再成功，
      继续每分钟重试只是白烧轮询。**自动暂停**
    - ``rate_limit``：上游限流 —— 只记录，不计入失败数
    - 其余：维持原样，计入失败数
    """
    if status == "gone":
        return "resource_gone", _ACTION_PAUSE
    if error and _RATE_LIMIT_RE.search(error):
        return "rate_limit", _ACTION_RECORD
    if status in ("offline", "timeout"):
        return status, _ACTION_COUNT
    return "internal", _ACTION_COUNT


async def _open_run_record(schedule_id: str, *, trigger: str) -> str | None:
    """开一条 run 记录并把 id 放进 ContextVar。失败不影响任务本身。"""
    try:
        async with async_session_factory() as db:
            row = InstanceScheduleRun(
                schedule_id=schedule_id, trigger=trigger, status="running",
            )
            db.add(row)
            await db.commit()
            _CURRENT_RUN_ID.set(row.id)
            return row.id
    except Exception:  # noqa: BLE001 — 记不上历史是遗憾，不该让任务跑不成
        logger.warning(
            "schedule %s: failed to open run record", schedule_id, exc_info=True,
        )
        return None


async def _close_run_record(
    status: str, *, error_type: str | None = None,
    error: str | None = None, session_id: str | None = None,
) -> None:
    """收尾当前这条 run 记录。没有开成功过就什么都不做。

    **幂等**：已经收过尾的行原样返回。``execute_schedule_run`` 的 finally 里有一
    条兜底调用，负责捞住那些不走任何 ``_mark_*`` 的早退路径；没有这道幂等，它会
    把刚刚记成 success 的行盖成 failed。
    """
    run_id = _CURRENT_RUN_ID.get()
    if not run_id:
        return
    try:
        async with async_session_factory() as db:
            row = await db.get(InstanceScheduleRun, run_id)
            if row is None or row.finished_at is not None:
                return
            row.status = status
            row.error_type = error_type
            row.error = (error or "")[:_ERROR_MAX_LEN] or None
            if session_id:
                row.session_id = session_id
            row.finished_at = datetime.now(timezone.utc)
            await db.commit()
    except Exception:  # noqa: BLE001
        logger.warning("failed to close run record %s", run_id, exc_info=True)


async def _set_running(schedule_id: str) -> None:
    async with async_session_factory() as db:
        schedule = await db.get(InstanceSchedule, schedule_id)
        if schedule is not None:
            schedule.last_run_at = datetime.now(timezone.utc)
            schedule.last_status = "running"
            schedule.last_error = None
            await db.commit()


async def _mark_failure(
    schedule_id: str, status: str, error: str, session_id: str | None = None
) -> None:
    """记一次失败，按 :func:`_classify_failure` 的分级决定处置。

    ``status='gone'`` 是内部用的分级信号，落库时归一成 ``'failed'`` —— 界面上的
    状态灯只认原有那几个值，不该为了分级多一种颜色。
    """
    error_type, action = _classify_failure(status, error)
    stored_status = "failed" if status == "gone" else status
    instance_id = None

    async with async_session_factory() as db:
        schedule = await db.get(InstanceSchedule, schedule_id)
        if schedule is None:
            return
        instance_id = schedule.instance_id
        schedule.last_status = stored_status
        schedule.last_error = (error or "")[:_ERROR_MAX_LEN]
        if action == _ACTION_COUNT:
            schedule.consecutive_failures = (schedule.consecutive_failures or 0) + 1
        elif action == _ACTION_PAUSE:
            schedule.consecutive_failures = (schedule.consecutive_failures or 0) + 1
            schedule.is_active = False
            schedule.paused_reason = (error or "")[:_PAUSED_REASON_MAX_LEN]
        if session_id:
            schedule.last_session_id = session_id
        await db.commit()

    await _close_run_record(
        stored_status, error_type=error_type, error=error, session_id=session_id,
    )

    # 出站 webhook：无人值守的定时任务失败正是外部系统要知道的那类事。
    # dispatch_event 永不抛异常，这里不用再包一层。
    await webhook_delivery.dispatch_event(
        webhook_delivery.EVENT_SCHEDULE_PAUSED
        if action == _ACTION_PAUSE
        else webhook_delivery.EVENT_SCHEDULE_FAILED,
        instance_id=instance_id, object_id=schedule_id,
    )

    if action == _ACTION_PAUSE:
        logger.warning(
            "instance schedule %s auto-paused (%s): %s", schedule_id, error_type, error
        )
    else:
        logger.warning(
            "instance schedule %s run failed (status=%s, type=%s): %s",
            schedule_id, stored_status, error_type, error,
        )


async def _mark_halted(schedule_id: str, status: str, reason: str) -> None:
    """按下暂停而不是记一次失败。

    与 ``_mark_failure`` 的区别只有一处：**不动 ``consecutive_failures``**。
    撞预算不是任务失败，是我们主动没让它跑；把它计进失败次数会让界面上的失败
    计数一路涨到调高预算为止，而那个数字本该说的是「这个任务在坏掉」。
    """
    async with async_session_factory() as db:
        schedule = await db.get(InstanceSchedule, schedule_id)
        if schedule is None:
            return
        schedule.last_status = status
        schedule.last_error = (reason or "")[:_ERROR_MAX_LEN]
        await db.commit()
    await _close_run_record(status, error_type=status, error=reason)


async def _mark_success(schedule_id: str, session_id: str) -> None:
    async with async_session_factory() as db:
        schedule = await db.get(InstanceSchedule, schedule_id)
        if schedule is None:
            return
        now = datetime.now(timezone.utc)
        schedule.last_status = "success"
        schedule.last_error = None
        schedule.consecutive_failures = 0
        schedule.last_succeeded_at = now
        schedule.last_session_id = session_id
        # 成功了就把自动暂停的原因清掉：留着会让界面显示一条与现状矛盾的说明。
        schedule.paused_reason = None
        await db.commit()
    await _close_run_record("success", session_id=session_id)


async def execute_schedule_run(schedule_id: str, *, manual: bool = False) -> None:
    """Execute one run of an instance schedule end-to-end.

    Loads the schedule/instance/creator, spins up a workbench session, sends the
    prompt to the instance over the tunnel, and drives an AgentEventEmitter so the
    run replays in /agentos. Updates the schedule's last_* status either way.
    """
    if schedule_id in _RUNNING:
        logger.info("instance schedule %s already running, skip", schedule_id)
        return
    _RUNNING.add(schedule_id)
    await _open_run_record(schedule_id, trigger="manual" if manual else "schedule")
    try:
        await _run_inner(schedule_id, manual=manual)
    except Exception as e:  # noqa: BLE001 — background task must not crash the loop
        logger.exception("instance schedule %s unexpected error", schedule_id)
        await _mark_failure(schedule_id, "failed", f"内部错误: {e}")
    finally:
        _RUNNING.discard(schedule_id)
        # 兜底：_run_inner 里那条「调度已不存在」的早退不走任何 _mark_*，
        # 不收尾的话这行会永远停在 running。
        await _close_run_record("failed", error_type="internal", error="未收尾")
        _CURRENT_RUN_ID.set(None)


async def _run_inner(schedule_id: str, *, manual: bool) -> None:
    from app.schemas.agent_event import RunTrigger, StopReason
    from app.services import workbench_service, workspace_message_service as msg_service
    from app.services.agent_event_emitter import AgentEventEmitter
    from app.services.tunnel import tunnel_adapter
    from app.services.tunnel_stream_consumer import ChatFrameState, apply_chat_frame

    # 1. 加载调度、实例、创建者。
    async with async_session_factory() as db:
        schedule = (await db.execute(
            select(InstanceSchedule).where(
                InstanceSchedule.id == schedule_id,
                not_deleted(InstanceSchedule),
            )
        )).scalar_one_or_none()
        if schedule is None:
            logger.info("instance schedule %s gone, skip", schedule_id)
            return
        instance = (await db.execute(
            select(Instance).where(
                Instance.id == schedule.instance_id, not_deleted(Instance)
            )
        )).scalar_one_or_none()
        user = await db.get(User, schedule.created_by)
        name = schedule.name
        prompt = schedule.message_template
        timeout_minutes = schedule.timeout_minutes
        instance_id = schedule.instance_id
        is_proactive = schedule.is_proactive or prompt.startswith("[PROACTIVE]")

        # 预算门禁。定时任务的预算是**累计**的：每次触发都新建会话，按单次算
        # 门禁永远在 used=0 时执行，等于没设。累计也正是这类任务的真实敞口 ——
        # 天天跑、没人看。单次跑飞由下面的 timeout_minutes 墙钟兜住。
        schedule_budget = await session_budget.schedule_budget_status(db, schedule)

    if schedule_budget.exhausted:
        logger.warning(
            "instance schedule %s halted: token budget exhausted (%s/%s)",
            schedule_id, schedule_budget.used, schedule_budget.limit,
        )
        await _mark_halted(
            schedule_id, "budget",
            f"累计 token 预算已用尽（{schedule_budget.used}/{schedule_budget.limit}），"
            "调高预算后自动恢复",
        )
        return

    if instance is None or user is None:
        # 'gone' 是给 _classify_failure 的分级信号：引用的实例或创建者已经没了，
        # 这个任务永远不会再成功，继续每分钟重试只是白烧轮询 —— 自动暂停。
        await _mark_failure(schedule_id, "gone", "实例或创建者已不存在，任务已自动暂停")
        return

    # Strip [PROACTIVE] prefix from the prompt for display
    if is_proactive and prompt.startswith("[PROACTIVE] "):
        prompt = prompt[len("[PROACTIVE] "):]
    elif is_proactive and prompt.startswith("[PROACTIVE]"):
        prompt = prompt[len("[PROACTIVE]"):].lstrip()

    await _set_running(schedule_id)

    # 2. 准备 workbench 会话（首次 link 会触发 channel 部署 + Pod 重启）。
    session_id = None
    workspace_id = None
    conversation_id = None
    model_override = None
    effort_override = None
    try:
        async with async_session_factory() as db:
            wb = await workbench_service.ensure_workbench(db, user)
            workspace_id = wb["workspace_id"]
            title = f"主动跟进：{name} {datetime.now():%m-%d %H:%M}" if is_proactive else f"定时任务：{name} {datetime.now():%m-%d %H:%M}"
            session = await workbench_service.create_workbench_session(
                db, workspace_id, user.id, title=title, instance_id=instance_id,
                # 串起这个定时任务历次触发的所有会话，累计用量靠它求和。
                schedule_id=schedule_id,
            )
            await db.commit()
            session_id = session.id
            conversation_id = session.conversation_id
            model_override = session.model_override
            effort_override = session.effort_override
    except Exception as e:  # noqa: BLE001
        await _mark_failure(schedule_id, "failed", f"创建工作台会话失败: {e}")
        return

    # 3. 先落用户消息（离线也保留记录），再确认实例连接。
    # 主动消息存储时保留 [PROACTIVE] 前缀，前端据此显示「主动跟进」标识；
    # 发给 agent 的 prompt 已剥离前缀（见上方 strip 逻辑）。
    storage_content = f"[PROACTIVE] {prompt}" if is_proactive else prompt
    async with async_session_factory() as db:
        await msg_service.record_message(
            db,
            workspace_id=workspace_id,
            sender_type="user",
            sender_id=user.id,
            sender_name=user.name,
            content=storage_content,
            conversation_id=conversation_id,
        )
        await db.commit()

    if instance_id not in tunnel_adapter.connected_instances:
        connected = await tunnel_adapter.wait_until_connected(
            instance_id, timeout=_WAIT_CONNECT_TIMEOUT
        )
        if not connected:
            await _mark_failure(
                schedule_id, "offline", "AI 员工实例未连接", session_id=session_id
            )
            return

    # 4. 构造消息并驱动流。
    session_dir = f"/root/.openclaw/workspace/{session_id}"
    from app.services.memory_service import build_memory_context
    async with async_session_factory() as mem_db:
        memory_ctx = await build_memory_context(instance, mem_db)

    memory_section = ""
    if memory_ctx:
        memory_section = (
            "\n\n你的长期记忆（从过往对话中自动提取，用于指导你的回复）:\n"
            f"{memory_ctx}\n\n"
            "请基于以上记忆自然地融入回复，不要机械地复述记忆内容。\n"
        )

    context_prompt = (
        "你是用户的工作台 AI 助手，负责帮助用户完成各项任务。"
        f"本次会话的专属文件目录是 {session_dir}/，"
        "你生成或保存的所有文件都必须写入该目录，目录不存在时先创建。"
        "本消息由实例定时任务自动触发，请直接执行任务，无需等待用户进一步确认。"
        f"{memory_section}"
    )
    messages = [
        {"role": "system", "content": context_prompt},
        {"role": "user", "content": prompt},
    ]

    async with async_session_factory() as emit_db:
        emitter = AgentEventEmitter(
            db=emit_db,
            session_id=session_id,
            user_id=user.id,
            instance_id=instance_id,
            model=model_override or "default",
            goal=prompt,
            trigger=RunTrigger.SCHEDULE.value,
        )
        await emitter.start()

        # 帧翻译与累计量收口在 tunnel_stream_consumer，这里只管调度自己的控制流
        # （预算门禁、超时、失败记账）。
        frame_state = ChatFrameState()
        budget_stopped = False
        # 轮内预算门禁。定时任务的预算是累计的，前面查的是历次触发的总账，
        # 这里查的是本次触发跑到一半烧超没有。
        budget_guard = await session_budget.in_turn_guard(
            emit_db, instance_id=instance_id, status=schedule_budget,
        )
        try:
            async with asyncio.timeout(timeout_minutes * 60):
                chat_stream = await tunnel_adapter.send_chat_request(
                    instance_id, messages, workspace_id=workspace_id, stream=True,
                    # 与工作台单聊同口径：会话继承的默认模型要一起送下去，
                    # 否则定时任务会用引擎上一次被切到的那个模型。
                    model=model_override or "",
                    effort=effort_override or "",
                )
                request_id = getattr(chat_stream, "request_id", None)
                async for chunk_msg in chat_stream:
                    # 与工作台单聊同一套：撞上限先让引擎收手，再读到收尾帧把
                    # 本轮真实用量记上。说明见 session_budget.InTurnBudgetGuard。
                    if not budget_stopped and await budget_guard.tripped(emit_db):
                        budget_stopped = True
                        logger.info(
                            "instance schedule %s hit budget mid-turn (session=%s)",
                            schedule_id, session_id,
                        )
                        if request_id:
                            try:
                                await tunnel_adapter.send_chat_cancel(
                                    instance_id, request_id,
                                )
                            except Exception as e:  # noqa: BLE001
                                logger.warning(
                                    "budget stop cancel failed: schedule=%s err=%s",
                                    schedule_id, e,
                                )
                    outcome = await apply_chat_frame(emitter, chunk_msg, frame_state)
                    if outcome == "error":
                        # 用量跟着 error 帧一起记，口径与 done 相同：失败的轮次
                        # 一样烧了 token，定时任务反复失败尤其该被预算拦下。
                        err = frame_state.error or "unknown"
                        await emitter.run_error(
                            err,
                            input_tokens=frame_state.input_tokens,
                            output_tokens=frame_state.output_tokens,
                            cached_tokens=frame_state.cached_tokens,
                        )
                        await _mark_failure(
                            schedule_id, "failed", str(err), session_id=session_id
                        )
                        return
                    if outcome == "done":
                        break
        except asyncio.TimeoutError:
            await workbench_service.persist_agent_reply(
                workspace_id=workspace_id, conversation_id=conversation_id,
                instance_id=instance_id, content=frame_state.full_response,
                run_id=emitter.run_id, session_id=session_id,
            )
            await emitter.run_aborted()
            await _mark_failure(
                schedule_id, "timeout",
                f"执行超过 {timeout_minutes} 分钟未完成", session_id=session_id,
            )
            return
        except ConnectionError as e:
            await emitter.run_error(str(e), retryable=True)
            await _mark_failure(schedule_id, "offline", str(e), session_id=session_id)
            return
        except Exception as e:  # noqa: BLE001
            await emitter.run_error(f"stream failed: {e}")
            await _mark_failure(schedule_id, "failed", str(e), session_id=session_id)
            return

        full_response = frame_state.full_response
        await emitter.run_completed(
            input_tokens=frame_state.input_tokens,
            output_tokens=frame_state.output_tokens or len(full_response),
            cached_tokens=frame_state.cached_tokens,
            final_summary=full_response[:200] if full_response else None,
            stop_reason=(
                StopReason.BUDGET_REACHED if budget_stopped else StopReason.END_TURN
            ),
        )

    await workbench_service.persist_agent_reply(
        workspace_id=workspace_id, conversation_id=conversation_id,
        instance_id=instance_id, content=frame_state.full_response,
        run_id=emitter.run_id, session_id=session_id,
    )
    await _mark_success(schedule_id, session_id)
    logger.info(
        "instance schedule '%s' run completed (schedule=%s, session=%s, manual=%s)",
        name, schedule_id, session_id, manual,
    )
