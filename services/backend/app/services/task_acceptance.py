"""验收标准由独立 grader 判定，不再由智能体自己打勾（P2-B-2）。

`WorkspaceTask.acceptance_criteria` 一直是我们手上现成的 rubric——用户看得见、
一条一条写好的验收标准。问题在打分权：那个字段的 `done` 原本由智能体自己调
``update_task`` 推进，也就是**被评的人给自己打勾**，正是官方 outcome 要用独立上下文
避免的「被实现选择带偏」。

这里把两半接上：

- ``update_task`` 不再接受智能体送来的 `done`（见 ``workspace_service``），
- run 收尾时把这一轮动过的任务交给 :mod:`app.services.outcome_grader` 逐条评一遍，
  评出来的结果写回 `done`。

**只评这一轮真的动过的任务。** 判据与任务兜底扫描（``session_tasks``）一致：本工作区
内 ``updated_at >= run 起始时刻``、且由本实例创建或指派给本实例的行。把会话里所有
任务每轮重评一遍既贵（一个任务一次推理），又会把早就完成的任务反复翻案。

**评不动就不动。** grader 不可用、超时、返回不可解析时，`done` 保持原样——评估是
增强项，不能因为它把已经完成的任务打回去。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime

from app.services import outcome_grader

logger = logging.getLogger(__name__)

#: 一轮最多评几个任务。每个任务一次平台推理，收尾阶段用户还在等这条回复。
MAX_TASKS_PER_RUN = 3

#: 判定的署名。前端靠它区分「grader 判的」与「人工打的勾」（P2-B-3）。
JUDGED_BY_GRADER = "grader"

#: 理由留痕的长度上限，跟 ``AcceptanceItem.reason`` 的字段约束对齐。
REASON_MAX = 500


async def grade_touched_tasks(
    emitter,
    *,
    workspace_id: str,
    session_id: str,
    instance_id: str | None,
    since: datetime,
    deliverable: outcome_grader.Deliverable,
    objective: str = "",
) -> list[str]:
    """评这一轮动过的任务，返回要补发的 SSE。

    ``instance_id`` 为空（全局调度等无实例场景）时不做——没有可靠的归属判据，
    与 ``session_tasks.sweep_unlinked_tasks`` 同一条理由。

    整段是 best-effort：任何异常只记日志，绝不让收尾失败。
    """
    if instance_id is None or deliverable.empty:
        return []

    try:
        return await _grade(
            emitter,
            workspace_id=workspace_id, session_id=session_id,
            instance_id=instance_id, since=since,
            deliverable=deliverable, objective=objective,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("验收判定失败: run=%s error=%s", emitter.run_id, e)
        return []


async def _grade(
    emitter,
    *,
    workspace_id: str,
    session_id: str,
    instance_id: str,
    since: datetime,
    deliverable: outcome_grader.Deliverable,
    objective: str,
) -> list[str]:
    from sqlalchemy import or_, select

    from app.core.deps import async_session_factory
    from app.models.workspace_task import WorkspaceTask
    from app.schemas.agent_event import TaskBrief

    out: list[str] = []
    async with async_session_factory() as db:
        rows = (await db.execute(
            select(WorkspaceTask).where(
                WorkspaceTask.workspace_id == workspace_id,
                WorkspaceTask.deleted_at.is_(None),
                WorkspaceTask.updated_at >= since,
                WorkspaceTask.acceptance_criteria.is_not(None),
                or_(
                    WorkspaceTask.created_by_instance_id == instance_id,
                    WorkspaceTask.assignee_instance_id == instance_id,
                ),
            ).order_by(WorkspaceTask.created_at)
        )).scalars().all()

        graded = 0
        for task in rows:
            if graded >= MAX_TASKS_PER_RUN:
                break
            items = _parse(task.acceptance_criteria)
            if not items or all(i.get("done") for i in items):
                # 没有标准、或者全都判过了——没有可评的东西。
                continue

            grade = await outcome_grader.grade(
                db,
                objective=objective or task.title,
                deliverable=deliverable,
                rubric=[str(i.get("text") or "") for i in items],
                purpose="task_acceptance",
            )
            graded += 1
            if grade.degraded or not grade.items:
                # 评不动就不动，别把已完成的条目打回去。
                continue

            updated = _apply(items, grade.items)
            if updated == items:
                continue
            task.acceptance_criteria = json.dumps(updated, ensure_ascii=False)
            await db.commit()
            out.append(await emitter.task_updated(
                TaskBrief(
                    id=task.id, seq=task.seq, title=task.title, status=task.status,
                    priority=task.priority,
                    assignee_instance_id=task.assignee_instance_id,
                ),
                changed=["acceptance_criteria"],
            ))
    return out


def _parse(raw: str | None) -> list[dict]:
    """读出验收标准。存的是 Text 里的 JSON 数组，形状坏了就当没有。"""
    try:
        parsed = json.loads(raw or "")
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [i for i in parsed if isinstance(i, dict) and i.get("text")]


def _apply(
    items: list[dict], verdicts: tuple[outcome_grader.RubricVerdict, ...],
) -> list[dict]:
    """把逐条判定写回条目。

    **只加不减**：判定为满足的置 `done=True`，判定为不满足的**保持原样**而不是回退
    成 False。一条已经完成的标准，可能这一轮的交付里根本没再提它——那不代表它没做。
    要把某条打回去是人的决定，不是 grader 的。

    判定理由一并留痕（P2-B-3）：`judged_by="grader"` + `reason`。判为不满足时也写——
    「还差什么」正是用户要看的那句话。**已经打勾的条目整条不动**：那个勾可能是人工
    打的，覆上 grader 的署名等于把功劳记错人。
    """
    by_text = {v.text: v for v in verdicts}
    out: list[dict] = []
    for item in items:
        verdict = by_text.get(str(item.get("text") or ""))
        new = dict(item)
        if verdict is not None and not item.get("done"):
            new["done"] = verdict.met
            new["judged_by"] = JUDGED_BY_GRADER
            new["reason"] = (verdict.reason or "")[:REASON_MAX]
        out.append(new)
    return out
