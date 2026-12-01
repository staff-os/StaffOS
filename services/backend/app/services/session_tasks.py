"""对话内任务识别——把 agent 的黑板任务动作放大成对话可见的 task.* 事件。

agent 通过技能脚本 ``staffos_blackboard.py`` 打黑板任务 API；那次 HTTP 请求不
带 run 上下文，API 内部的 ``broadcast_event`` 也就无从知道任务属于哪一轮对话。
所以关联只能在工作台 SSE 流这一侧做：黑板 API 在调用者是 AI 员工时于响应体附一
个 ``_task_event`` 信封，该响应原样成为 agent 的工具结果回流到流里，这里识别信
封、回写会话/run 归属，再 emit 事件。

为什么认信封而不认工具名：agent 实际执行的是
``Bash("python3 staffos_blackboard.py create_task ...")``，工具名与命令行会随
提示词漂移，openclaw / qwenpaw 两条链路的工具事件形态也不同。信封对调用形态完
全无感，且带得回新建任务的 id。

放在 service 层的理由同 ``session_artifacts``：全局调度编排不能反向 import
API 层，而它未来要复用同一套识别口径。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.agent_event_emitter import AgentEventEmitter

logger = logging.getLogger(__name__)

ENVELOPE_KEY = "_task_event"

# 单个 run 内允许 emit 的任务事件上限。超出后任务照常落库，只是不再往对话流里
# 塞卡片——防止提示词跑偏的 agent 把会话刷成任务墙。
MAX_TASK_EVENTS_PER_RUN = 8

# 从 stdout 文本里捞 JSON 对象用。agent 走 Bash 调脚本时，工具结果是脚本的整段
# 输出，JSON 前后可能夹着日志行。
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def extract_task_envelope(result: Any) -> dict | None:
    """从工具结果里捞出 ``_task_event`` 信封。

    结果有三种形态，逐个试：
      1. dict —— MCP 风格工具，结果已是结构化对象；
      2. JSON 字符串 —— 桥接层做过一次序列化；
      3. 夹着 JSON 的文本 —— Bash 调脚本，stdout 里可能混着日志行。

    识别不出返回 None。任何解析异常都吞掉：这是对话流的旁路增强，不该让一个畸形
    的工具结果把整轮对话打断。
    """
    try:
        return _extract(result)
    except Exception as e:  # noqa: BLE001 — 旁路增强，任何异常都不该外溢
        logger.debug("任务信封解析失败（忽略）: %s", e)
        return None


def _extract(result: Any) -> dict | None:
    if isinstance(result, dict):
        return _validate(result.get(ENVELOPE_KEY))

    if isinstance(result, list):
        # MCP 风格的内容块数组：逐块下钻，取第一个命中的。
        for item in result:
            found = _extract(item)
            if found is not None:
                return found
        return None

    if not isinstance(result, str):
        return None

    # 整体就是 JSON 的情况
    text = result.strip()
    if text.startswith("{"):
        try:
            return _validate(json.loads(text).get(ENVELOPE_KEY))
        except (json.JSONDecodeError, AttributeError):
            pass

    # 夹在文本里的 JSON。信封关键字不在就直接放弃，省下正则回溯。
    if ENVELOPE_KEY not in text:
        return None
    m = _JSON_OBJECT_RE.search(text)
    if m is None:
        return None
    try:
        parsed = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return _validate(parsed.get(ENVELOPE_KEY)) if isinstance(parsed, dict) else None


def _validate(envelope: Any) -> dict | None:
    """信封形状校验：必须有 kind 与带 id 的 task。"""
    if not isinstance(envelope, dict):
        return None
    if envelope.get("kind") not in ("created", "updated"):
        return None
    task = envelope.get("task")
    if not isinstance(task, dict) or not task.get("id"):
        return None
    return envelope


async def link_task_to_session(
    task_id: str, *, session_id: str, run_id: str,
) -> None:
    """回写任务的会话/run 归属。

    用独立 DB 会话：调用方的 db 正被 SSE 生成器持有，中途 commit 会打乱它的事务
    边界（与 workbench_service.persist_agent_reply 同样的理由）。

    只在归属为空时写入——重复的 update_task 不该把任务的"出生地"改成最后一次
    改动它的那轮对话。
    """
    from sqlalchemy import update

    from app.core.deps import async_session_factory
    from app.models.workspace_task import WorkspaceTask

    try:
        async with async_session_factory() as db:
            await db.execute(
                update(WorkspaceTask)
                .where(
                    WorkspaceTask.id == task_id,
                    WorkspaceTask.session_id.is_(None),
                    WorkspaceTask.run_id.is_(None),
                )
                .values(session_id=session_id, run_id=run_id)
            )
            await db.commit()
    except Exception as e:  # noqa: BLE001
        # 任务本身已经落库了，丢的只是归属关系，不该让对话流跟着失败。
        logger.warning("回写任务会话归属失败: task=%s error=%s", task_id, e)


async def emit_task_event(
    emitter: AgentEventEmitter,
    envelope: dict,
    *,
    session_id: str,
    emitted_task_ids: set[str],
) -> str | None:
    """回写归属并 emit 对应的 task.* 事件，返回 SSE 编码。

    超出单 run 事件上限时返回 None（任务已落库，只是不再进对话流）。
    """
    from app.schemas.agent_event import TaskBrief

    task_dict = envelope["task"]
    task_id = str(task_dict["id"])

    if len(emitted_task_ids) >= MAX_TASK_EVENTS_PER_RUN and task_id not in emitted_task_ids:
        logger.warning(
            "run 内任务事件超过上限 %d，停止推送: run=%s task=%s",
            MAX_TASK_EVENTS_PER_RUN, emitter.run_id, task_id,
        )
        return None

    await link_task_to_session(task_id, session_id=session_id, run_id=emitter.run_id)
    emitted_task_ids.add(task_id)

    try:
        brief = TaskBrief(**task_dict)
    except Exception as e:  # noqa: BLE001 — 信封字段与协议不同步时降级跳过
        logger.warning("任务信封字段与事件协议不匹配: %s", e)
        return None

    if envelope["kind"] == "created":
        return await emitter.task_created(brief)
    changed = envelope.get("changed")
    return await emitter.task_updated(
        brief, changed=[str(c) for c in changed] if isinstance(changed, list) else [],
    )


async def sweep_unlinked_tasks(
    emitter: AgentEventEmitter,
    *,
    workspace_id: str,
    session_id: str,
    instance_id: str | None,
    since: datetime,
    emitted_task_ids: set[str],
) -> list[str]:
    """run 收尾兜底：补发本轮内漏掉的任务事件。

    信封可能因工具结果截断、脚本被改写、agent 换了别的调用路径而丢失。这里按时间
    窗补一次：本工作区内 ``updated_at >= run 起始时刻`` 且尚未 emit 过的任务。

    时间窗内可能混进其它 agent 的任务（多 AI 工作区），故只认由本实例创建或指派
    给本实例的行。``instance_id`` 为空（全局调度等无实例场景）时不做兜底——没有
    可靠的归属判据，宁可少发也不要把别人的任务塞进这轮对话。
    """
    if instance_id is None:
        return []

    from sqlalchemy import or_, select

    from app.core.deps import async_session_factory
    from app.models.workspace_task import WorkspaceTask
    from app.schemas.agent_event import TaskBrief

    try:
        async with async_session_factory() as db:
            rows = (await db.execute(
                select(WorkspaceTask).where(
                    WorkspaceTask.workspace_id == workspace_id,
                    WorkspaceTask.deleted_at.is_(None),
                    WorkspaceTask.updated_at >= since,
                    or_(
                        WorkspaceTask.created_by_instance_id == instance_id,
                        WorkspaceTask.assignee_instance_id == instance_id,
                    ),
                ).order_by(WorkspaceTask.created_at)
            )).scalars().all()
    except Exception as e:  # noqa: BLE001
        logger.warning("任务兜底扫描失败: run=%s error=%s", emitter.run_id, e)
        return []

    out: list[str] = []
    for t in rows:
        if t.id in emitted_task_ids:
            continue
        if len(emitted_task_ids) >= MAX_TASK_EVENTS_PER_RUN:
            break
        await link_task_to_session(t.id, session_id=session_id, run_id=emitter.run_id)
        emitted_task_ids.add(t.id)
        brief = TaskBrief(
            id=t.id, seq=t.seq, title=t.title, status=t.status,
            priority=t.priority, assignee_instance_id=t.assignee_instance_id,
        )
        # 兜底一律按 created 发：漏掉信封时前端根本没见过这个任务，
        # 发 updated 会让 reducer 收到一个没有前身的更新。
        out.append(await emitter.task_created(brief))
    return out


async def block_dangling_tasks(
    *, run_id: str, reason: str,
) -> None:
    """run 中断/出错时，把本轮推到 in_progress 却没收尾的任务标为 blocked。

    不这么做，这些任务会永远挂在"进行中"，任务面板与成功率统计都会被污染。
    与 persist_agent_reply 同属收尾路径，同样是 best-effort：失败只记日志。
    """
    from sqlalchemy import update

    from app.core.deps import async_session_factory
    from app.models.workspace_task import WorkspaceTask

    try:
        async with async_session_factory() as db:
            result = await db.execute(
                update(WorkspaceTask)
                .where(
                    WorkspaceTask.run_id == run_id,
                    WorkspaceTask.status == "in_progress",
                    WorkspaceTask.deleted_at.is_(None),
                )
                .values(status="blocked", blocker_reason=reason)
            )
            await db.commit()
            if result.rowcount:
                logger.info(
                    "run 中断，%d 个进行中任务已标记为受阻: run=%s",
                    result.rowcount, run_id,
                )
    except Exception as e:  # noqa: BLE001
        logger.warning("中断任务收敛失败: run=%s error=%s", run_id, e)
