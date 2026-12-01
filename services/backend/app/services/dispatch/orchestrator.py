"""调度编排 —— 从「一句目标」到「一份交付」。

流程：召回候选 → 判断由谁来做 → 执行 → 汇总。前两步复用 ``services/triage``，
执行用 ``services/delegation`` 的调用语义（有返回值、失败可区分、超时真中止）。

**主轴只有一个分岔**（``route_of``，方案见
``docs/任务交互流程整理-通用助手与群聊升级.md`` §4.1）：

- ``self`` —— 通用助手自己做完，留在这条单聊里，**唯一不建群的分支**；
- ``delegate`` —— 交给员工，一律建群（``single`` 与 ``group`` 只差群里拉几个人）。

``delegate`` 这一路默认**只有用户自己开口要转手时才走得通**：平台级的自动建群
开关（``dispatch/settings.py``，默认关）关着时，「谁更专业」不再是平台可以据以
组队的理由。要恢复「平台自行判断该不该组队」的老行为，在管理端把它打开。

因此**建群发生在决策之后**：此前是召回到候选就建群，简单问题也会莫名冒出一个
群聊。代价是群里看不到决策前的那段分析，补偿方式是把它放到单聊里说 —— 它本来
就该在那儿，建群时再由推荐组合那条消息一次性带进去。

**输出两路 SSE**，用不同 event 名分开，避免把编排元信息塞进 AgentEvent 协议：

- ``event: agent`` —— 标准 AgentEvent（run.started / plan.* / step.* / tool.* /
  message.delta / run.completed），由 ``AgentEventEmitter`` 落库，断线可重放；
- ``event: dispatch`` —— 编排层元信息（候选清单、决策、确认门、每次委派的结果），
  payload 用 ``type`` 区分阶段。

**run 树**：顶层 run 代表调度器这一回合；每次委派另建一条子 run（挂
``parent_run_id`` + ``dispatch_run_id``），把被委派者的思考、工具调用、正文完整
落到它名下。子 run 的事件只落库不进 SSE —— 两条 run 的事件编号各自从 1 开始，
混进同一条流会让 SSE 的 ``id:``（断线重连锚点）不再单调。父流用
``tool.invoked`` / ``tool.progress`` / ``tool.completed`` 表达这次委派，
``child_run_id`` 放在 args 里供前端下钻。

**本期不做**：
- 委派并行 —— 顺序执行，多人时总耗时受 ``TOTAL_BUDGET_S`` 兜住；
- 子任务拆解 —— 多人时每位拿到同一个目标 + 自己的定位提示（多视角），
  按能力切分子任务需要 planner 再出一轮结构化输出；
- 委派结果不满意时重新规划 —— 一轮定人，不满意由用户再说一句（会话内可多轮）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.agent_run import AgentRun
from app.models.dispatch_run import TERMINAL_STATES, DispatchRun, DispatchState
from app.models.triage_decision import TriageDecision, TriageStatus
from app.models.user import User
from app.models.workbench_session import WorkbenchSession
from app.schemas.agent_event import (
    PlanStep,
    RunTrigger,
    StepStatus,
    StopReason,
    ToolSource,
)
from app.schemas.triage import (
    CLARIFY_MAX_ROUNDS,
    GROUP_MEMBER_MAX,
    CandidateOut,
    TriagePlan,
)
from app.services import (
    builtin_agents,
    delegation,
    llm_internal,
    outcome_grader,
    session_budget,
)
from app.services.agent_event_emitter import AgentEventEmitter
from app.services.agent_run_registry import agent_run_registry
from app.services.delegation import DelegationStatus
from app.services.dispatch import settings as dispatch_settings
from app.services.sandbox_snapshot import (
    diff_snapshot,
    merge_artifact_candidates,
    probe_sandbox_file,
    select_delivered_artifacts,
    snapshot_sandbox_files,
)
from app.services.session_artifacts import (
    FILE_WRITE_TOOLS,
    SEND_FILE_TOOLS,
    SESSION_DIR_PATTERN,
    build_file_artifact,
    build_group_file_artifact,
    build_group_file_attachment,
    extract_file_path_arg,
    group_dir_prompt,
    group_root_rel,
    normalize_group_relpath,
    normalize_sandbox_relpath,
    qwenpaw_tool_result_ok,
    session_dir_prompt,
    workspace_relpath,
)
from app.services.tool_source import map_tool_source
from app.services.triage import matcher, objective_hash, planner

logger = logging.getLogger(__name__)

# 调度器在 handoff 事件里的身份名，前端据此把非委派段落归给平台
DISPATCHER = "通用助手"

# 调度器落库时的发送者 id。它不是实例，``WorkspaceMessage.sender_id`` 也没有外键，
# 用一个固定合成值即可；与前端 `dispatch/dispatcher.ts` 的 `DISPATCHER_AGENT.id` 同值。
DISPATCHER_SENDER_ID = "__dispatcher__"

# 顶层 run 的 model 字段：调度器不是某个引擎实例，用固定标识占位
DISPATCHER_MODEL = "platform-dispatcher"

# 父流里表示「把活交给某位员工」的工具名。前端按这个名字渲染成员工卡片而非
# 普通工具调用。
DELEGATE_TOOL = "delegate_to_agent"

# 单次委派的静默超时（秒）。调度是用户等待路径，多人时还要留出汇总时间。
# 只要智能体还在产出数据（含心跳）就持续等待，只有连续无数据超过此值才判定超时。
# 可通过 DISPATCH_PER_DELEGATION_IDLE_TIMEOUT_S 环境变量覆盖。
PER_DELEGATION_IDLE_TIMEOUT_S = settings.DISPATCH_PER_DELEGATION_IDLE_TIMEOUT_S
# 一次编排里所有委派的总时长预算。超出后剩余成员标记 skipped，
# 用已有结果汇总 —— 拿到部分交付好过整体超时。可通过 DISPATCH_TOTAL_BUDGET_S 环境变量覆盖。
TOTAL_BUDGET_S = settings.DISPATCH_TOTAL_BUDGET_S

# 汇总用的 LLM 参数。汇总失败不算编排失败，退化为按员工分段拼接。
# 走后台档：委派本身已经跑了几分钟，最后这一步多等几秒换一份合并好的交付是划算的。
_SUMMARY_TIMEOUT_S = llm_internal.DEFAULT_TIMEOUT_S
_SUMMARY_MAX_TOKENS = 1500
# 送进汇总 prompt 的单个成员正文上限，防止几万字的产出撑爆上下文
_SUMMARY_EXCERPT_CHARS = 4000

# 平台兜底作答的 LLM 参数。兜底是用户等待路径的最后一段，给得比汇总宽一些：
# 它要独立回答整个目标，而不只是合并已有正文 —— 超时了用户就什么都拿不到。
_FALLBACK_TIMEOUT_S = llm_internal.LONG_TIMEOUT_S
_FALLBACK_MAX_TOKENS = 2000
# 自动换人重试所需的最少剩余预算。低于它就别开新一轮委派了，直接兜底 ——
# 半途被总预算掐断的委派对用户毫无价值。
_RETRY_MIN_BUDGET_S = 30.0

# 一位员工最多跑几轮（首轮 + 追问）。追问是额外的等待成本，给两次补救机会足够；
# 再多就该换人或收尾了。
_MAX_DELEGATION_ROUNDS = 3

# grader 的迭代上限。收尾确认轮也要占一轮追问，所以这里比总轮次少 1 ——
# 「最多委派 3 轮」的成本口径不因为接上 grader 而变。评估参数（模型、超时、
# prompt）都在 :mod:`app.services.outcome_grader` 里，两条链路共用。
_MAX_GRADE_ITERATIONS = _MAX_DELEGATION_ROUNDS - 1

_FALLBACK_SYSTEM_PROMPT = (
    "你是这个 AI 员工平台的通用助手。本次没有 AI 员工能接下用户的任务"
    "（没有员工开启自动路由，或被派去的员工没能给出结果），现在由你直接作答。\n"
    "要求：\n"
    "- 先把力所能及的部分做完 —— 能凭知识回答的直接给结论与内容，不要只讲流程；\n"
    "- 你没有任何工具：不能联网检索、不能执行命令、不能生成或下载文件。凡是"
    "需要这些能力才能完成的部分，明确说清楚做不到，不要编造结果、链接或文件名；\n"
    "- 结尾用一句话提示：可以在智能体设置里为合适的 AI 员工开启「参与自动路由」，"
    "再发一次这个任务就能由它来做；\n"
    "- 用中文，Markdown 组织，不要 emoji。"
)

# 首条群消息的 LLM 参数。走交互档 —— 它卡在用户点完确认到看见群之间；生成失败
# 只让这条消息的成色差一点，退化模板照样把事情说清楚。
_BRIEF_TIMEOUT_S = llm_internal.INTERACTIVE_TIMEOUT_S
_BRIEF_MAX_TOKENS = 800
# 送进 brief prompt 的单聊历史条数与单条正文上限
_BRIEF_HISTORY_LIMIT = 20
_BRIEF_EXCERPT_CHARS = 1200

_BRIEF_SYSTEM_PROMPT = (
    "你要以**用户本人的口吻**写一段话，发到刚为这件事建好的协作群里，让群里的 "
    "AI 员工知道要做什么。用第一人称（「我」），像用户自己在群里发言，"
    "不要出现「用户」「助手」这类第三人称转述，也不要写称呼和落款。\n"
    "结构：\n"
    "- 先一段任务背景（这件事的由来与现在的状况）；\n"
    "- 再一个「期望产出」编号列表，每条是一件具体的、能交付的东西；\n"
    "- 再一个「分工」列表，按给定的成员与职责逐条写；\n"
    "- 最后一句推进请求。\n"
    "**只能写用户说过或明确认可的信息。**不要引入用户没提过的预算、期限、"
    "技术选型、数量指标或任何其他约束 —— 拿不准的一律不写，宁可少一句。\n"
    "用中文，Markdown 组织，不要 emoji，不要一级标题，控制在 400 字以内。"
)

_SUMMARY_SYSTEM_PROMPT = (
    "你是一个任务汇总助手。多位 AI 员工分别对同一个目标给出了自己的答复，"
    "请合并成一份给用户看的交付。要求：\n"
    "- 直接给结论与内容，不要复述任务、不要说「根据各位员工的回复」；\n"
    "- 观点一致的合并成一条，冲突的明确指出分歧和各自理由；\n"
    "- 保留具体数据、路径、代码等可核对的细节，不要概括掉；\n"
    "- 如果给了文件清单，结尾用一句话点出这些文件名（它们会作为附件挂在你这条"
    "消息下面供下载），不要编造下载链接或路径；\n"
    "- 用中文，Markdown 组织，不要 emoji。"
)


async def _create_group(
    db: AsyncSession,
    *,
    run: DispatchRun,
    user_id: str,
    objective: str,
    cluster_id: str,
    name: str = "",
) -> str | None:
    """为本次调度创建协作群（空群），返回 workspace_id。

    **建出来就是正式群**，不打 ``is_temporary``：用户已经在方案卡上确认过一次，
    再要他事后点一次「保存为群组」是把同一个决定问两遍。列表长度改由
    ``services/dispatch/group_archive`` 的「N 天无消息自动归档」来控。

    只建壳：员工要到真正派活时才逐个邀请（见 ``_invite_member``）。用户因此看到
    的是一条真实的协作时间线 —— 通用助手先分析、再把人一个个拉进来 —— 而不是
    一上来就一屋子人干等着。没人加入的空壳由 ``_drop_empty_workspace`` 收走。

    群里的开场消息也不在这里发：那是 ``_open_group`` 的事（群的由来 +
    ``_seed_group_brief`` 写的任务简报），顺序即用户进群后看到的时间线。

    *name* 是建群方案里那个群名（planner 归纳的短名），留空时退回目标原文前若干
    字 —— 那是此前唯一的口径，也是存量 run 没有方案时的落点。

    失败时返回 None —— 群聊是增强项，不能阻塞核心委派流程。
    """
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    name = (name or "").strip() or (
        objective.strip().replace("\n", " ")[:_GROUP_NAME_MAX] or "任务协作"
    )
    project = await _session_project(db, run.session_id)
    try:
        ws_info = await workspace_service.create_workspace(
            db, user_id,
            WorkspaceCreate(
                name=name, description=objective[:500], cluster_id=cluster_id,
            ),
            project_id=project.id if project else None,
        )
    except Exception as exc:  # noqa: BLE001 — 建群失败退化为原有单聊模式
        logger.warning("dispatch: create group workspace failed: %s", exc)
        return None

    run.workspace_id = ws_info.id
    await db.commit()
    return ws_info.id


async def _dispatcher_say(
    db: AsyncSession,
    workspace_id: str | None,
    content: str,
    *,
    attachments: list[dict] | None = None,
) -> None:
    """通用助手在群里说一句话。

    调度的分析、选人理由、任务分派、核查结论原本只走 dispatch SSE，群聊视图里
    看不见 —— 用户只看到员工凭空开始干活。这些话必须落到群消息里，协调过程才
    是可见的。失败只记日志：群聊可见性是增强项，不能拖垮委派。
    """
    if not workspace_id or not content.strip():
        return
    try:
        from app.api.workspaces import broadcast_event
        from app.services import workspace_message_service as msg_service

        await msg_service.record_message(
            db,
            workspace_id=workspace_id,
            sender_type="assistant",
            sender_id=DISPATCHER_SENDER_ID,
            sender_name=DISPATCHER,
            content=content,
            message_type="chat",
            attachments=attachments,
        )
        broadcast_event(workspace_id, "message:new", {"workspace_id": workspace_id})
    except Exception as exc:  # noqa: BLE001 — 群聊消息是增强项
        logger.warning(
            "dispatch: dispatcher message to workspace %s failed: %s",
            workspace_id, exc,
        )


async def _invite_member(
    db: AsyncSession, workspace_id: str, instance_id: str, user_id: str,
) -> None:
    """把员工拉进协作群。

    实现在 ``workspace_service.invite_agent_idempotent``（拉人、广播加入提示、失败
    不抛都在那儿），与通用助手转交群外同事共用同一份 —— 拉人是群的事，不是调度
    独有的事。这里留个转发是因为调度侧的调用点都按这个名字读。
    """
    from app.services import workspace_service

    await workspace_service.invite_agent_idempotent(
        db, workspace_id, instance_id, user_id,
    )


async def _drop_empty_workspace(db: AsyncSession, run: DispatchRun) -> None:
    """收走没有任何 AI 员工加入的空群壳子。

    群在委派之前就建好（好让用户立刻看到通用助手在分析），所以决策定不出人、
    或候选全部邀请失败时会留下一个空群。不清理的话侧边栏会堆一串点进去什么
    都没有的群。
    """
    ws_id = run.workspace_id
    if not ws_id:
        return
    try:
        from app.models.workspace_agent import WorkspaceAgent
        from app.services import workspace_service

        has_member = await db.scalar(
            select(WorkspaceAgent.id).where(
                WorkspaceAgent.workspace_id == ws_id,
                WorkspaceAgent.deleted_at.is_(None),
            ).limit(1)
        )
        if has_member:
            return
        await workspace_service.delete_workspace(db, ws_id)
        run.workspace_id = None
        await db.commit()
        logger.info("dispatch: dropped empty temp workspace %s", ws_id)
    except Exception as exc:  # noqa: BLE001 — 清理失败不影响已完成的调度
        logger.warning(
            "dispatch: drop empty workspace %s failed: %s", ws_id, exc,
        )


# 计划骨架的步骤 id。固定三步，让前端能稳定定位而不依赖顺序。
_STEP_RECALL = "recall"
_STEP_DECIDE = "decide"
_STEP_EXECUTE = "execute"


def sse_dispatch(payload: dict[str, Any]) -> str:
    """编排层事件的 SSE 编码。不带 ``id:`` —— 断线重放走 AgentRunEvent。"""
    return f"event: dispatch\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _session_project(db: AsyncSession, session_id: str):
    """会话归属的项目（单归属），未归属返回 None。"""
    from app.models.project import Project
    from app.models.workbench_session import WorkbenchSession

    return await db.scalar(
        select(Project)
        .join(WorkbenchSession, WorkbenchSession.project_id == Project.id)
        .where(
            WorkbenchSession.id == session_id,
            Project.deleted_at.is_(None),
        )
    )


def _plan_steps(running: str | None = None, done: set[str] | None = None) -> list[PlanStep]:
    """渲染三步骨架的当前状态。"""
    done = done or set()
    titles = [
        (_STEP_RECALL, "找出可能胜任的 AI 员工"),
        (_STEP_DECIDE, "判断由谁来做"),
        (_STEP_EXECUTE, "执行并汇总"),
    ]
    steps = []
    for sid, title in titles:
        if sid in done:
            status = StepStatus.DONE
        elif sid == running:
            status = StepStatus.RUNNING
        else:
            status = StepStatus.PENDING
        steps.append(PlanStep(id=sid, title=title, status=status))
    return steps


# 一轮调度的去向。``single`` 与 ``group`` 在这里合并 —— 二者只差群里拉几个人，
# 不再决定要不要建群（见 docs/任务交互流程整理-通用助手与群聊升级.md §4.1）。
DispatchRoute = Literal["self", "clarify", "delegate"]


def route_of(plan: TriagePlan) -> DispatchRoute:
    """这一轮该由通用助手自己做、先反问一句，还是交给员工（并为此建群）。

    主轴只有这一个分岔：**这件事通用助手自己做得完，还是要交给员工。**
    ``clarify`` 不在这条轴上 —— 它是「先别急着分岔」，问完再从头判一次。

    定出人就直接执行，不看置信度 —— 用户保留纠错权（换人 / 停止），但不承担
    选择义务。定不出人（``ask``、或 LLM 给的 id 全是编的）同样不回头问用户：
    「没人比通用助手更合适」正是 ``self`` 的定义，让它接住即可。连通用助手都
    不可用时后面还有 ``_system_fallback``，见 ``_run_self``。
    """
    if plan.decision == "clarify":
        # question 空的 clarify 到不了这里（planner 已按降级处理），但真漏过来了
        # 也不能停在一个没有问题的反问上 —— 那是个死局，用户看不到该答什么。
        return "clarify" if plan.question else "self"
    if plan.decision == "self":
        return "self"
    return "delegate" if plan.chosen_ids else "self"


def _decision_payload(
    run: DispatchRun,
    plan: TriagePlan,
    candidates: list[CandidateOut],
) -> dict[str, Any]:
    return {
        "dispatch_run_id": run.id,
        "triage_decision_id": run.triage_decision_id,
        "decision": plan.decision,
        # 前端只需要认「自己做」还是「交出去」，不必再把 single/group/ask 各自
        # 的含义复述一遍（``decision`` 原样保留供回放与排查）。
        "route": route_of(plan),
        "chosen_ids": plan.chosen_ids,
        "coordinator_id": plan.coordinator_id,
        "confidence": plan.confidence,
        "reason": plan.reason,
        "llm_used": plan.llm_used,
        # 交出去的那一路要先摆一张**建群方案卡**（见 ``_group_plan_payload``）。
        # 这与已废除的「由谁来做」确认门不是同一件事：卡上是一份已经定好的方案，
        # 用户不点也会由前端倒计时自动前进，不点不走的是那张旧卡。
        # self 分支没有副作用可言，直接开跑。
        "needs_confirm": route_of(plan) == "delegate",
        "candidates": [c.model_dump() for c in candidates],
    }


# 推荐组合表格里「擅长领域」一列的截断长度：一行扫得完，扫不完的进群再问。
_STRENGTH_MAX_CHARS = 40


def _table_cell(text: str) -> str:
    """把一段自述压成能放进 Markdown 表格单元格的一行。"""
    return " ".join((text or "").split()).replace("|", "／")


def _recommendation_message(
    plan: TriagePlan, candidates: list[matcher.Candidate],
) -> str:
    """选人结果的表格式说明 —— 建群之前先把「为什么是这些人」讲清楚。

    现状是决策一出视图就硬切到群聊，用户看不到平台挑了谁、凭什么挑。三列比一段
    散文更容易扫，数据全在 ``Candidate`` 里（``description`` 是人设里的定位，
    ``summary`` 是能力画像，``online`` 是隧道连接状态），不需要额外查询。

    同一段文案在单聊里流式发一遍、在群里落一条 —— 用户在哪边都能看到同一个交代。
    """
    by_id = {c.instance_id: c for c in candidates}
    chosen = [by_id[i] for i in plan.chosen_ids if i in by_id]
    if not chosen:
        return plan.reason

    lines = [
        f"这件事我建议交给 {len(chosen)} 位更专业的员工：",
        "",
        "| 专业方向 | 匹配员工 | 擅长领域 |",
        "| --- | --- | --- |",
    ]
    for c in chosen:
        field = _table_cell(c.description) or "综合"
        strength = (
            _table_cell(c.summary)[:_STRENGTH_MAX_CHARS]
            or "、".join(str(k) for k in c.keywords[:4])
            or "—"
        )
        lines.append(f"| {field} | {_table_cell(c.name)} | {strength} |")

    offline = [c.name for c in chosen if not c.online]
    if not offline:
        lines.append("")
        lines.append(
            "都在线，我这就建个群把人拉齐，背景我一并带过去。" if len(chosen) > 1
            else "他在线，我这就建个群把人请进来，背景我一并带过去。"
        )
    else:
        lines.append("")
        lines.append(
            f"其中 {'、'.join(offline)} 当前离线，回复可能会慢一些。"
            "我先建群把人拉齐，背景一并带过去。"
        )
    if plan.reason:
        lines.append("")
        lines.append(plan.reason)
    return "\n".join(lines)


# 群名上限。planner 要的是 8 个汉字以内，这里是兜底截断的硬边界。
_GROUP_NAME_MAX = 48


def _group_name(plan: TriagePlan, objective: str) -> str:
    """这个群该叫什么。

    优先用 planner 归纳的 ``group_name``（一直有这个字段，dispatch 链路此前没用
    过），取不到时退回目标原文的前若干字 —— 那是此前唯一的口径。
    """
    name = " ".join((plan.group_name or "").split())
    if name:
        return name[:_GROUP_NAME_MAX]
    return objective.strip().replace("\n", " ")[:_GROUP_NAME_MAX] or "任务协作"


def _member_role(candidate: matcher.Candidate) -> str:
    """建群方案里这位成员的一句职责。

    ``description`` 是人设里的定位（「竞品调研专家」），``summary`` 是能力画像。
    定位优先 —— 用户扫方案卡时要的是「他来干嘛」，不是他的完整履历。
    """
    role = _table_cell(candidate.description) or _table_cell(candidate.summary)
    if not role:
        role = "、".join(str(k) for k in candidate.keywords[:3])
    return role[:_STRENGTH_MAX_CHARS]


async def _session_messages(db: AsyncSession, session_id: str) -> list:
    """这条任务会话在单聊里的消息，按时间正序。

    建群链路要用它两次、在两个请求里：摆方案卡时数「将同步 N 条上下文、M 个
    附件」，用户确认后把它压成首条群消息的素材。取不到时返回空列表 —— 两个用途
    都能在没有历史时降级，少一句预览远好过让整张卡发不出去。
    """
    from app.models.workspace_message import WorkspaceMessage

    try:
        session = await db.get(WorkbenchSession, session_id)
        if session is None or not session.conversation_id:
            return []
        return list((await db.execute(
            select(WorkspaceMessage).where(
                WorkspaceMessage.conversation_id == session.conversation_id,
                WorkspaceMessage.deleted_at.is_(None),
            ).order_by(WorkspaceMessage.created_at.asc())
        )).scalars().all())
    except Exception as exc:  # noqa: BLE001 — 上下文是增强项，不值得拖垮建群
        logger.warning("dispatch: session messages for %s failed: %s", session_id, exc)
        return []


def _file_attachments(rows: list) -> list[dict]:
    """会话消息上的文件附件。citation 是引用来源的展示元数据，不是附件。"""
    return [
        att
        for row in rows
        for att in (getattr(row, "attachments", None) or [])
        if isinstance(att, dict) and att.get("type") != "citation"
    ]


async def _context_stats(db: AsyncSession, session_id: str) -> dict[str, int]:
    """建群时会被同步过去的东西有多少 —— 卡上那句「将同步 N 条上下文、M 个附件」。"""
    rows = await _session_messages(db, session_id)
    return {"messages": len(rows), "attachments": len(_file_attachments(rows))}


async def _group_plan_payload(
    db: AsyncSession,
    *,
    run: DispatchRun,
    plan: TriagePlan,
    candidates: list[matcher.Candidate],
    objective: str,
) -> dict[str, Any]:
    """建群方案 —— 摆给用户看的那张卡的全部内容。

    **这不是已废除的「由谁来做」确认门**（见 docs/任务交互流程整理-通用助手与群聊
    升级.md §4.3 的对照表）：那张卡上是一堆候选、必须选、不选就卡死；这张卡上是一
    份已经定好的方案，用户不操作也会由前端倒计时自动前进。改这里之前先读那张表。

    ``members`` 只含**被选中**的人，顺序即 ``chosen_ids`` 的顺序（coordinator 不
    一定在首位，前端按 ``coordinator_id`` 自行标注）。
    """
    by_id = {c.instance_id: c for c in candidates}
    members = [
        {
            "instance_id": c.instance_id,
            "name": c.name,
            "role": _member_role(c),
            "online": c.online,
        }
        for c in (by_id[i] for i in plan.chosen_ids if i in by_id)
    ]
    return {
        "group_name": _group_name(plan, objective),
        # 群目标就是用户的原话：这张卡是给用户看的，改写只会让他怀疑平台听错了
        "goal": objective,
        "members": members,
        "coordinator_id": plan.coordinator_id,
        "context": await _context_stats(db, run.session_id),
    }


# 群里的第一条消息：说清这个群是怎么来的。用户在单聊里看到的推荐表格不往群里
# 搬 —— 那是「为什么是这些人」，是说给用户听的；群里要的是「我们要干什么」，
# 由紧随其后的任务简报（``_seed_group_brief``）来说。
_GROUP_ORIGIN_NOTE = "本群由通用助手根据你与它的对话创建。"


def _plan_members(group_plan: dict[str, Any]) -> list[dict]:
    """方案里的成员条目，滤掉脏数据（``group_plan`` 是 JSONB，读回来什么都可能）。"""
    return [m for m in (group_plan.get("members") or []) if isinstance(m, dict)]


def _brief_fallback(group_plan: dict[str, Any], note: str = "") -> str:
    """首条群消息的退化模板 —— LLM 不可用时的兜底。

    同样以用户口吻写：这条消息落库时的发送者就是用户本人，第三人称转述会当场
    露馅。只拼已经确定的东西（目标原话、方案里的分工、用户自己的补充），一个字
    都不推断 —— 这正是模板比 LLM 更安全的地方。
    """
    lines: list[str] = []
    goal = str(group_plan.get("goal") or "").strip()
    if goal:
        lines.append(f"我想推进这件事：{goal}")
    members = _plan_members(group_plan)
    if members:
        lines.append("")
        lines.append("分工：")
        for m in members:
            role = str(m.get("role") or "").strip()
            name = str(m.get("name") or "").strip()
            lines.append(f"- {name} — {role}" if role else f"- {name}")
    if note.strip():
        lines.append("")
        lines.append(f"补充：{note.strip()}")
    lines.append("")
    lines.append("请各位按分工开始，有拿不准的地方直接在群里问我。")
    return "\n".join(lines)


def _brief_history(rows: list) -> str:
    """单聊记录压成「发言人：正文」，作为写简报的素材。"""
    lines = []
    for row in rows[-_BRIEF_HISTORY_LIMIT:]:
        content = str(getattr(row, "content", "") or "").strip()
        if not content:
            continue
        who = "我" if getattr(row, "sender_type", "") == "user" else str(
            getattr(row, "sender_name", "") or "助手"
        )
        lines.append(f"{who}：{content[:_BRIEF_EXCERPT_CHARS]}")
    return "\n".join(lines)


async def _seed_group_brief(
    db: AsyncSession,
    workspace_id: str,
    *,
    run: DispatchRun,
    group_plan: dict[str, Any],
    note: str = "",
) -> None:
    """把整段背景压成一条**以用户身份发出**的首条群消息。

    不把单聊记录一条条搬进群：群成员要的是一份能直接开工的任务简报，不是一段
    人机对话的流水。以用户身份发而不是助手转述，三个后果都成立 —— 成员对「用户
    说的」和「另一个 AI 转述的」权重天然不同；隧道链路取最近 30 条群消息做上下文
    （``tunnel/adapter._do_deliver``），这条天然是那个锚点，首轮委派与后续 @ 的
    上下文口径自动统一；用户后续在群里追问时，上文是他自己说过的话，语气与指代
    都连得上。

    代价是平台以用户的名义说了一段 LLM 生成的话，所以 prompt 里那条「只写用户
    说过或明确认可的信息」是硬约束而不是修辞 —— 凭空冒出来的预算或期限，群里
    所有人都会当成他的要求去做。用户的改写入口是方案卡上的「补充说明」
    （*note*），它原样并入。

    会话附件挂在这条消息上，员工据此取文件。生成失败退化为模板拼接；整条发不
    出去也只记日志 —— 群已经建好了，没有简报照样能派活。
    """
    rows = await _session_messages(db, run.session_id)
    content = _brief_fallback(group_plan, note)
    history = _brief_history(rows)
    if history:
        members = "\n".join(
            f"- {m.get('name', '')} — {m.get('role', '')}"
            for m in _plan_members(group_plan)
        )
        drafted = await llm_internal.chat_completion(
            db, _BRIEF_SYSTEM_PROMPT,
            f"我和助手的对话：\n{history}\n\n"
            f"我要办的事：\n{run.objective}\n\n"
            f"群里的成员与各自职责：\n{members or '（无）'}\n\n"
            f"我另外补充的：{note.strip() or '（无）'}",
            temperature=0.3, max_tokens=_BRIEF_MAX_TOKENS,
            timeout=_BRIEF_TIMEOUT_S, purpose="dispatch_group_brief",
        )
        if drafted and drafted.strip():
            content = drafted.strip()
        else:
            logger.info("dispatch: group brief LLM unavailable, using template")

    try:
        from app.api.workspaces import broadcast_event
        from app.services import workspace_message_service as msg_service

        user = await db.get(User, run.user_id)
        await msg_service.record_message(
            db,
            workspace_id=workspace_id,
            sender_type="user",
            sender_id=run.user_id,
            sender_name=user.name if user else "用户",
            content=content,
            message_type="chat",
            attachments=_file_attachments(rows) or None,
        )
        broadcast_event(workspace_id, "message:new", {"workspace_id": workspace_id})
    except Exception as exc:  # noqa: BLE001 — 简报是增强项，不阻塞委派
        logger.warning(
            "dispatch: seed group brief to workspace %s failed: %s", workspace_id, exc,
        )


async def _cluster_of(db: AsyncSession, instance_ids: list[str]) -> str:
    """这批实例所在的集群 —— 建群必须落在某个集群上。

    正常路径从候选身上取，但 ``resume`` 里的召回是软失败（拿不到候选也要把活派
    出去），那时只能直接问实例表。取第一个有集群的：跨集群的成员在决策阶段就已经
    被 ``planner._same_cluster_subset`` 裁掉了。
    """
    from app.models.instance import Instance

    for instance_id in instance_ids:
        inst = await db.get(Instance, instance_id)
        if inst is not None and inst.cluster_id:
            return inst.cluster_id
    return ""


async def _open_group(
    db: AsyncSession,
    *,
    run: DispatchRun,
    user_id: str,
    target_ids: list[str],
    candidates: list[matcher.Candidate],
    note: str = "",
) -> str | None:
    """按已确认的方案把群建起来。返回 workspace_id（建不出来时 None）。

    建群失败不抛：群是协作的载体不是任务的前提，退化成「没有群的委派」照样
    能把活干完（``_delegate_one`` 全程判 ``ws_id``）。
    """
    group_plan = dict(run.group_plan or {})
    if note.strip():
        # JSONB 要整体赋值 SQLAlchemy 才认脏；就地改 dict 不会写回去。
        group_plan["note"] = note.strip()
        run.group_plan = group_plan
        await db.commit()

    by_id = {c.instance_id: c for c in candidates}
    cluster_id = next(
        (by_id[i].cluster_id for i in target_ids if i in by_id and by_id[i].cluster_id),
        "",
    ) or await _cluster_of(db, target_ids)

    ws_id = await _create_group(
        db, run=run, user_id=user_id, objective=run.objective,
        cluster_id=cluster_id, name=str(group_plan.get("group_name") or ""),
    )
    if not ws_id:
        return None
    # 顺序即用户进群后看到的时间线：先交代这个群哪来的，再是他自己的任务简报。
    await _dispatcher_say(db, ws_id, _GROUP_ORIGIN_NOTE)
    await _seed_group_brief(db, ws_id, run=run, group_plan=group_plan, note=note)
    return ws_id


def _assistant_candidate(inst) -> matcher.Candidate:
    """把通用助手实例包成 Candidate，好让 ``_delegate_one`` 有名字与定位可用。"""
    return matcher.Candidate(
        instance_id=inst.id,
        name=inst.agent_display_name or inst.name or DISPATCHER,
        description=inst.agent_label or "",
        summary="", keywords=[], cluster_id=inst.cluster_id or "",
        online=True, score=0.0,
    )


async def _ready_assistant(db: AsyncSession):
    """就绪的通用助手实例；还没下发完或不在 ``running`` 时返回 None。

    定位一律走 ``builtin_agents.find_general_assistant``（``is_builtin`` +
    ``template_slug``），不要按名字或 slug 硬找 —— 用户可以给它改名，同一模板也
    可能被自建实例撞名。
    """
    from app.models.instance import InstanceStatus

    inst = await builtin_agents.find_general_assistant(db)
    if inst is None or inst.status != InstanceStatus.running:
        return None
    return inst


# workspace 根兜底扫描的深度：根目录本身 + 两层子目录。agent 不守约定时通常
# 就近写在根或一个新建的项目子目录里，再深就是它的中间过程了。
_ROOT_SWEEP_DEPTH = 3


def _skip_root_sweep_dir(name: str) -> bool:
    """workspace 根兜底扫描要跳过的目录。

    ``group/`` 已按约定单独扫过；uuid 形式的目录是工作台单聊的会话目录，里面
    的文件不属于本轮委派。
    """
    return name == "group" or SESSION_DIR_PATTERN.match(name) is not None


def _assignment_message(
    name: str, objective: str, candidate: matcher.Candidate | None, solo: bool,
) -> str:
    """通用助手在群里发出的任务分派。

    以 ``@名字`` 开头，与群聊里人工 @ 的写法一致 —— 用户接着在群里追问时看到的
    是同一种格式。多人协作时带上这位的定位，让分工在群里就能看明白。
    """
    head = f"@{name}"
    if not solo and candidate is not None and candidate.description:
        head += f"（{candidate.description}）"
    return f"{head} 请处理：{objective}"


async def _group_context_prompt(
    db: AsyncSession, *, workspace_id: str, instance_id: str, agent_name: str,
) -> str:
    """首轮委派要带的群上下文 —— 与用户在群里 @ 他时走的是同一套口径。

    此前首轮只给一句 objective，员工要等到用户在群里追问才第一次看见群的全貌，
    于是「首轮做的」和「追问后做的」像出自两个人。这里改成与
    ``tunnel/adapter._do_deliver`` 同源：同一个 ``build_context_prompt``，同样的
    群名、成员表、最近 30 条群消息 —— 首条群消息（用户身份的任务简报）就在里面。

    必须在成员入群、任务分派已经落到群里之后调用，否则员工在成员表里找不到自己。
    取不到时返回空串：上下文缺失只让答复变差，不该让委派发不出去。
    """
    from app.models.instance import Instance
    from app.models.node_card import NodeCard
    from app.models.workspace import Workspace
    from app.services import workspace_message_service as msg_service
    from app.services.knowledge.agent_prompt import fetch_agent_kbs
    from app.services.memory_service import build_memory_context

    try:
        ws = await db.get(Workspace, workspace_id)
        if ws is None:
            return ""
        members = [
            {"type": r[0], "name": r[1]}
            for r in (await db.execute(
                select(NodeCard.node_type, NodeCard.name).where(
                    NodeCard.workspace_id == workspace_id,
                    NodeCard.node_type.in_(["agent", "human"]),
                    NodeCard.deleted_at.is_(None),
                )
            )).all()
        ]
        instance = await db.get(Instance, instance_id)
        memory_ctx = await build_memory_context(instance, db) if instance else ""
        return msg_service.build_context_prompt(
            workspace_name=ws.name,
            agent_display_name=agent_name,
            current_instance_id=instance_id,
            members=members,
            recent_messages=await msg_service.get_recent_messages(
                db, workspace_id, limit=30,
            ),
            workspace_id=workspace_id,
            reachable_names=[m["name"] for m in members if m["name"]],
            available_kbs=await fetch_agent_kbs(db, instance_id),
            is_coordinator=(
                ws.coordinator_instance_id is not None
                and instance_id == ws.coordinator_instance_id
            ),
            memory_context=memory_ctx,
        )
    except Exception as exc:  # noqa: BLE001 — 上下文缺失不该让委派发不出去
        logger.warning(
            "dispatch: group context for ws=%s instance=%s failed: %s",
            workspace_id, instance_id, exc,
        )
        return ""


def _member_context(
    candidate: matcher.Candidate | None, solo: bool, file_dir_prompt: str = "",
    extra: str = "", group_context: str = "",
) -> str:
    """给被委派者的上下文提示。

    *group_context* 排在最前：它是「你在哪个群、群里有谁、大家已经说了什么」的
    背景，后面几句才是「这一轮你要怎么做」。顺序反了会让针对本轮的要求被一大段
    群历史盖过去。

    协作提示只在多人时给 —— 单人时目标原样转达，别干扰对方的判断。但
    *file_dir_prompt*（本次任务的专属文件目录）单人也要给：产物识别靠 diff 这个
    目录，对方写到别处平台就找不到，交付物在界面上等于不存在。这是功能前提，
    不是给判断加噪声。

    *extra* 是这一轮额外要说的话 —— self 分支的平台约束（``_self_platform_rules``）
    与用户带的附件清单都走这里。它排在协作提示之后、目录提示之前。
    """
    parts: list[str] = []
    if group_context:
        parts.append(group_context.rstrip() + "\n\n")
    if not solo:
        parts.append("这是一次多人协作，还有其他 AI 员工在并行处理同一个目标。")
        if candidate is not None and candidate.description:
            parts.append(f"你的定位是「{candidate.description}」。")
        parts.append("请只输出你专长范围内的部分，不确定的地方直接说不确定。")
    if extra:
        parts.append(extra)
    if file_dir_prompt:
        parts.append(file_dir_prompt)
    return "".join(parts)


async def _load_top_run(db: AsyncSession, dispatch_run_id: str) -> AgentRun | None:
    """取一条编排的顶层 AgentRun（子 run 都带 parent_run_id）。"""
    return (await db.execute(
        select(AgentRun).where(
            AgentRun.dispatch_run_id == dispatch_run_id,
            AgentRun.parent_run_id.is_(None),
            AgentRun.deleted_at.is_(None),
        ).order_by(AgentRun.started_at.desc()).limit(1)
    )).scalars().first()


async def _persist_turn(
    session: WorkbenchSession, run_id: str, content: str,
) -> None:
    """把这一回合挂进会话历史。

    刷新后的回放靠 ``WorkspaceMessage.run_id`` 反查事件流 —— 没有这条记录，整轮
    调度（计划、委派卡片、汇总正文）在刷新后会凭空消失。正文为空也要写：此时只
    挂 run_id，不动会话预览（``allow_empty`` 的既有语义）。

    自开会话落库，因此可以在取消路径上调用。失败只记日志：历史丢一条比把用户的
    流打断更可接受。
    """
    from app.services import workbench_service

    try:
        await workbench_service.persist_agent_reply(
            workspace_id=session.workspace_id,
            conversation_id=session.conversation_id,
            instance_id=DISPATCHER_SENDER_ID,
            sender_name=DISPATCHER,
            content=content,
            run_id=run_id,
            session_id=session.id,
            allow_empty=True,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("dispatch: persist turn for run %s failed: %s", run_id, exc)


# 澄清问答并进下一轮目标时的模板。做成一段能直接读的话而不是结构化字段，是因为
# 它有两个下游：planner 的 prompt，以及**委派给员工时的任务描述**。员工那边只
# 拿得到 objective，问答留在别处等于问了也白问。
_CLARIFY_MERGE = (
    "{objective}\n\n"
    "（我先前问过一句，用户已经回答）\n"
    "我问：{question}\n"
    "用户答：{answer}"
)


async def _pending_clarification(
    db: AsyncSession, session_id: str,
) -> DispatchRun | None:
    """本会话里那条正等着被回答的反问，没有则 None。

    只认**最近一条** run：中间隔了别的 run（用户问了别的、或点了什么）就说明那句
    反问已经被晾下了，再把它接上只会把不相干的问答拼进目标。
    """
    last = (await db.execute(
        select(DispatchRun).where(
            DispatchRun.session_id == session_id,
            DispatchRun.deleted_at.is_(None),
        ).order_by(DispatchRun.created_at.desc()).limit(1)
    )).scalars().first()
    if last is not None and last.state == DispatchState.clarifying:
        return last
    return None


async def _clarify_rounds(
    db: AsyncSession, session_id: str, *, exclude_id: str,
) -> int:
    """这条会话已经连着问了几轮。

    数**连续**的澄清轮：中间只要成功执行过一轮，就说明上一件事已经办完，新的
    需求该重新拿到完整的问询额度，而不是被上一件事的历史扣着。

    *exclude_id* 是正在跑的这条 run —— 它已经落库、且排在最前，不排掉的话
    ``planning`` 会立刻打断计数，额度就永远用不完。
    """
    states = (await db.execute(
        select(DispatchRun.state).where(
            DispatchRun.session_id == session_id,
            DispatchRun.id != exclude_id,
            DispatchRun.deleted_at.is_(None),
        ).order_by(DispatchRun.created_at.desc()).limit(CLARIFY_MAX_ROUNDS + 2)
    )).scalars().all()
    rounds = 0
    for state in states:
        if state not in (DispatchState.clarifying, DispatchState.clarified):
            break
        rounds += 1
    return rounds


async def _absorb_clarification(
    db: AsyncSession, session_id: str, answer: str,
) -> str:
    """用户这句话如果是在回答上一轮的反问，就把整段问答合并成新的目标。

    合并而不是只取回答：用户答的是「要中文的」，单看这四个字既召不回候选也判不出
    该谁做 —— 上一轮的目标必须一起带上。合并后那条 run 转 ``clarified`` 收口，
    它的使命（问出这一句）已经完成。
    """
    pending = await _pending_clarification(db, session_id)
    if pending is None:
        return answer

    merged = _CLARIFY_MERGE.format(
        objective=pending.objective,
        question=pending.clarify_question or "（问题内容已丢失）",
        answer=answer,
    )
    pending.state = DispatchState.clarified
    pending.summary = "需求澄清已回答"
    await db.commit()
    logger.info("dispatch: absorbed clarification from run %s", pending.id)
    return merged


async def _fail(
    db: AsyncSession,
    run: DispatchRun,
    emitter: AgentEventEmitter | None,
    message: str,
    *,
    message_key: str,
    candidates: list[dict] | None = None,
) -> AsyncIterator[str]:
    """把编排标记为失败并播报。候选带上去，让用户还能一键点选。"""
    run.state = DispatchState.failed
    run.error = message
    await db.commit()
    if emitter is not None:
        yield await emitter.run_error(message, retryable=True)
    yield sse_dispatch({
        "type": "failed",
        "dispatch_run_id": run.id,
        "message": message,
        "message_key": message_key,
        "retryable": True,
        "candidates": candidates or [],
    })


async def start(
    db: AsyncSession,
    *,
    user: User,
    session: WorkbenchSession,
    objective: str,
    attachments_text: str = "",
    approval_level: str = "",
) -> AsyncIterator[str]:
    """跑一轮调度。永不抛异常 —— 失败以 ``failed`` 事件收尾。

    落在确认门上时流会正常结束（不是断流），此后由 ``resume`` 接着跑。停在反问上
    时同样正常结束，但没有 resume —— 用户在会话里回的下一句话会开出新一轮，
    ``_absorb_clarification`` 负责把这轮的问答接过去。

    *attachments_text* 是用户这一轮带的附件（「附件: 名字 (URL)」几行）。它只在
    self 分支往下传：建群那一路的附件走另一条道 —— 已经挂在用户消息上，由
    ``_seed_group_brief`` 原样搬进首条群消息，群成员在群上下文里就能看到。

    *approval_level* 是输入框里选的工具审批档位，透传给执行这一轮的引擎。
    """
    # 用户这句话可能是在回答上一轮的反问。合并要在建 run **之前**做：召回、决策、
    # 委派全都只看 objective，只把回答（「要中文的」）传下去，三样全都会跑偏。
    objective = await _absorb_clarification(db, session.id, objective)

    run = DispatchRun(
        user_id=user.id, session_id=session.id,
        objective=objective, state=DispatchState.planning,
    )
    db.add(run)
    await db.commit()
    await db.refresh(run)

    emitter = AgentEventEmitter(
        db=db, session_id=session.id, user_id=user.id, instance_id=None,
        model=DISPATCHER_MODEL, goal=objective, dispatch_run_id=run.id,
        trigger=RunTrigger.DISPATCH.value,
    )

    recalled: list[dict] = []
    started = False

    # 预算门禁：与「项目已归档」同形，都是「状态不允许开新工作」。retryable 为
    # False —— 重试解决不了，得先调高预算。
    budget_status = await session_budget.session_budget_status(db, session)
    if budget_status.exhausted:
        run.state = DispatchState.failed
        run.error = f"token 预算已用尽（{budget_status.used}/{budget_status.limit}）"
        await db.commit()
        yield sse_dispatch({
            "type": "failed", "dispatch_run_id": run.id,
            "message": (
                f"token 预算已用尽（{budget_status.used}/{budget_status.limit}），"
                "调高预算后可继续"
            ),
            "message_key": "errors.workbench.budget_exhausted.session",
            "retryable": False, "candidates": [],
        })
        return

    # 项目上下文：归档项目禁止发起调度
    project = await _session_project(db, session.id)
    if project is not None and project.status == "archived":
        run.state = DispatchState.failed
        run.error = "项目已归档，不能发起调度"
        await db.commit()
        yield sse_dispatch({
            "type": "failed", "dispatch_run_id": run.id,
            "message": "项目已归档，不能发起调度",
            "message_key": "errors.project.archived",
            "retryable": False, "candidates": [],
        })
        return

    try:
        yield sse_dispatch({
            "type": "started", "dispatch_run_id": run.id, "objective": objective,
        })
        yield await emitter.start()
        started = True

        # ── 分诊开关（系统级，默认关）──────────────────────
        # 关着时不召回候选、不跑 planner：用户这句话直接交给通用助手执行，等价于
        # 「与通用助手直接对话」。分诊那层判断本身不稳定 —— 定给一位还没就绪的员
        # 工、把一句闲聊判成要组队，用户等来的都是绕远路的回复。开关打开才恢复
        # 「先分诊再决定派给谁」。
        if not await dispatch_settings.triage_enabled(db):
            async for sse in _run_self(
                db, run=run, emitter=emitter, objective=objective,
                reason="平台已关闭分诊编排，直接由通用助手执行",
                assistant=await _ready_assistant(db),
                auto_group=await dispatch_settings.auto_group_enabled(db),
                attachments_text=attachments_text, approval_level=approval_level,
                emit_plan=False,
            ):
                yield sse
            return

        yield await emitter.plan_created(_plan_steps(running=_STEP_RECALL))

        # ── 召回 ──────────────────────────────────────────
        yield await emitter.step_started(_STEP_RECALL)
        candidates = await matcher.recall_candidates(
            db, user.id, objective, project=project,
        )
        recalled = [c.to_dict() for c in candidates]
        yield await emitter.step_completed(
            _STEP_RECALL, status=StepStatus.DONE,
            summary=f"找到 {len(candidates)} 位可能胜任的员工",
        )
        yield sse_dispatch({
            "type": "candidates", "dispatch_run_id": run.id, "candidates": recalled,
        })

        # 通用助手实例是 self 分支的落点。没就绪（还没下发完 / 不在 running）时
        # 不给 planner 那个选项 —— 让它定出一个没人能执行的决策毫无意义。
        assistant = await _ready_assistant(db)

        # 平台允不允许**自动**拉人建群（系统级开关，默认关）。关着时 self 必须是
        # 一个可选项，哪怕通用助手还没就绪 —— 否则这一轮又会掉回「定得出人就派」，
        # 开关等于没开。助手不在时 ``_run_self`` 内部还有 ``_system_fallback``
        # 兜着，落点始终存在。
        auto_group = await dispatch_settings.auto_group_enabled(db)

        if not candidates:
            # 一个候选都没召回（没人开自动路由、或都不沾边）。这不是失败：
            # 「没人比通用助手更合适」正是 self 的定义，交给它即可。
            reason = _no_candidate_reason(project)
            yield await emitter.step_started(_STEP_DECIDE)
            yield await emitter.step_completed(
                _STEP_DECIDE, status=StepStatus.DONE, summary=reason,
            )
            async for sse in _run_self(
                db, run=run, emitter=emitter, objective=objective,
                reason=reason, assistant=assistant, auto_group=auto_group,
                attachments_text=attachments_text, approval_level=approval_level,
            ):
                yield sse
            return

        # ── 决策 ──────────────────────────────────────────
        yield await emitter.step_started(_STEP_DECIDE)
        # 反问也得有人开口，开口的是通用助手 —— 它不在就别给这个选项。轮次到顶时
        # 同样收起来，planner 会转而要求模型把假设说出口（见 ``_system_prompt``）。
        rounds = await _clarify_rounds(db, session.id, exclude_id=run.id)
        plan = await planner.decide(
            db, objective, candidates,
            allow_self=assistant is not None or not auto_group,
            allow_clarify=assistant is not None and rounds < CLARIFY_MAX_ROUNDS,
            auto_group=auto_group,
        )

        # 留痕本轮判断。status 保持 pending 而不置 done：done 会被 triage 的
        # 幂等复用（`_find_reusable` 只认 done 的 group）当成「已建好办公室」，
        # 而调度模式下并没有建。两条链路的处置各自记在自己的表里。
        decision = TriageDecision(
            user_id=user.id, objective=objective,
            objective_hash=objective_hash(objective),
            decision=plan.decision,
            candidate_ids=[c.instance_id for c in candidates],
            chosen_ids=plan.chosen_ids,
            coordinator_id=plan.coordinator_id,
            confidence=plan.confidence, reason=plan.reason,
            llm_used=plan.llm_used, status=TriageStatus.pending,
        )
        db.add(decision)
        await db.flush()
        run.triage_decision_id = decision.id
        await db.commit()

        yield await emitter.step_completed(
            _STEP_DECIDE, status=StepStatus.DONE, summary=plan.reason,
        )
        candidates_out = [CandidateOut(**c.to_dict()) for c in candidates]
        yield sse_dispatch({
            "type": "decided", **_decision_payload(run, plan, candidates_out),
        })

        # 信息不足以判断：以通用助手的身份问一句，把这一轮停在这里。
        # 不摆卡、不开确认端点 —— 出口就是用户在会话里正常回一句话。
        if route_of(plan) == "clarify":
            async for sse in _ask_clarification(
                db, run=run, emitter=emitter, plan=plan,
            ):
                yield sse
            return

        # 通用助手自己做（也含「定不出人」：ask、或 LLM 给的 id 全是编的）：
        # 留在单聊里，不建群、不拉人。这是唯一不建群的分支。
        if route_of(plan) == "self":
            async for sse in _run_self(
                db, run=run, emitter=emitter, objective=objective,
                reason=plan.reason or "没有能对得上这个任务的 AI 员工",
                assistant=assistant, auto_group=auto_group,
                attachments_text=attachments_text, approval_level=approval_level,
            ):
                yield sse
            return

        # ── 交给员工：先讲清楚选了谁，再摆一张建群方案卡 ────────
        # 建群时机在决策**之后**（此前是召回到候选就建，在决策之前）：那样每个
        # 沾边的问题都会莫名冒出一个群，连 self 分支都躲不掉。代价是群里看不到
        # 决策之前的分析，补偿方式是把这段话放在单聊里说 —— 它本来就该在那儿。
        recommendation = _recommendation_message(plan, candidates)
        for chunk in _chunks(recommendation):
            yield await emitter.message_delta(chunk)

        # 建群、拉人、发首条群消息全部推迟到 confirm 之后（见 ``resume``）：那些
        # 都是有副作用的动作，摆完方案再做，用户才有否决的机会。这一路流到此**正常
        # 结束**（不是断流），前端据 ``confirm_required`` 渲染方案卡，用户不操作时
        # 由倒计时自动 confirm。
        group_plan = await _group_plan_payload(
            db, run=run, plan=plan, candidates=candidates, objective=objective,
        )
        # 先把攒着的 delta 落库并对齐 last_event_id，再动 run 的状态：这一路是
        # 「流结束但 run 还活着」，下面那句 commit 会把 pending 的事件一起带走，
        # 不 flush 的话 last_event_id 就停在推荐表格之前，resume 接手时按它续号
        # 会撞 uq_agent_run_events_run_event。
        await emitter.flush()
        run.group_plan = group_plan
        run.state = DispatchState.awaiting_confirm
        # 推荐那段话就是这一回合的产出，写进 summary 才会被 finally 的
        # ``_persist_turn`` 挂进会话历史 —— 顺带更新会话的 last_message_at 与预览。
        # 不写的话这条任务会话在列表里排序键一直是 NULL（会话列表按
        # ``last_message_at desc nullslast`` 只取第一页），会话多的用户会看到它从
        # 左栏消失、对话页跟着退化成无身份态，方案卡也就没有落脚的地方。
        run.summary = recommendation
        await db.commit()
        # 与反问那一路同理：run 到此**收尾**（不是悬着），否则前端的「生成回复中…」
        # 会一直转，用户看着像卡死。resume 用 ``run_resumed`` 在同一条 run 上接着跑，
        # 前端据它把状态改回 running。
        # stop_reason 记 requires_action：这一轮停在等用户点确认，不是答完了。
        yield await emitter.run_completed(
            input_tokens=0, output_tokens=0,
            stop_reason=StopReason.REQUIRES_ACTION,
        )
        yield sse_dispatch({
            "type": "confirm_required",
            **_decision_payload(run, plan, candidates_out),
            "group_plan": group_plan,
        })
    except asyncio.CancelledError:
        # 客户端断开：编排不再有人接收，标记取消而不是留个永久 delegating
        run.state = DispatchState.cancelled
        await db.commit()
        raise
    except Exception as exc:  # noqa: BLE001 — SSE 里抛异常前端只看到断流
        logger.error("dispatch: run %s failed: %s", run.id, exc, exc_info=True)
        async for sse in _fail(
            db, run, emitter,
            "自动调度没能完成，请稍后重试",
            message_key="errors.dispatch.failed", candidates=recalled,
        ):
            yield sse
    finally:
        # 每个出口（停在确认门、失败、取消、正常收尾）都要挂历史，所以放 finally。
        # 顶层 run 还没建时不写：run_id 在 agent_runs 里尚无对应行。
        if started:
            await _persist_turn(session, emitter.run_id, run.summary or "")
        # 群比委派先建，所以每个出口都可能留下一个没人加入的空壳。
        await _drop_empty_workspace(db, run)


async def _ask_clarification(
    db: AsyncSession,
    *,
    run: DispatchRun,
    emitter: AgentEventEmitter,
    plan: TriagePlan,
) -> AsyncIterator[str]:
    """把反问说出去，这一轮到此为止。

    问题以**普通助手消息**流出，不是卡片：它要的是用户回一句话，而聊天框本来就在
    那儿。摆张卡反而要多设计一个「怎么答」的输入口，还得处理用户绕过卡直接打字的
    情况 —— 那正是这条路最可能发生的事。

    收尾发 ``run_completed`` 而不是让流悬着：这一轮的活确实干完了（问出了那句
    话）。接力棒在 ``_absorb_clarification`` 手里，靠 ``clarifying`` 状态传递。
    """
    yield await emitter.plan_updated(
        _plan_steps(running=_STEP_EXECUTE, done={_STEP_RECALL, _STEP_DECIDE}),
    )
    yield await emitter.step_started(_STEP_EXECUTE)
    for chunk in _chunks(plan.question):
        yield await emitter.message_delta(chunk)

    yield await emitter.step_completed(
        _STEP_EXECUTE, status=StepStatus.DONE, summary="已向用户确认需求",
    )
    # 与建群方案卡同理：先 flush 再动状态。下面那句 commit 会把攒着的 delta 一起
    # 带走，不对齐 last_event_id 的话，这条 run 的事件号就跟表里对不上了。
    await emitter.flush()
    run.clarify_question = plan.question
    run.state = DispatchState.clarifying
    run.summary = plan.question
    await db.commit()

    # stop_reason 记 requires_action：问题问出去了，这一轮停在等用户回话。
    yield await emitter.run_completed(
        input_tokens=0, output_tokens=0,
        stop_reason=StopReason.REQUIRES_ACTION,
    )
    yield sse_dispatch({
        "type": "clarify",
        "dispatch_run_id": run.id,
        "question": plan.question,
        "reason": plan.reason,
    })


# 每一轮 self 都随委派下发的平台约束。人设文件（general_assistant/agents.md）写着
# 同样的意思，但那是磁盘上的一份文档，模型可能读也可能不读、读了也可能被用户那句
# 「你就直接叫上他」盖过去；这段是每轮随上下文一起送到引擎面前的，比人设更硬。
#
# 拦的是同一条旁路：内置员工共享同一个 QwenPaw 宿主（同进程、同文件系统），通用助手
# 能用 execute_shell_command 直接调 `qwenpaw agents chat` 把任务投给同宿主的其他
# agent。模板的 tools.deny 只关得住 builtin_tools 里的同名工具，关不住 shell。
# 那条路造出来的协作不进平台的群、没有成员与共享文件区、不过交付核查。
_SELF_NO_SIDE_CHANNEL = (
    "【平台约束】你没有直接联系其他 AI 员工的手段：不要用 shell 调 "
    "`qwenpaw agents list/chat/submit` 之类的命令，不要读写其他员工的工作目录，"
    "也不要照引擎技能池里的多 agent 协作文档去点对点发消息。那样投出去的任务不进"
    "平台的群，没有群成员、没有共享文件区、不过交付核查，用户看到的「已委派」是假的。"
)

# 自动建群开着：转手是平台随时可以替用户做的一个动作，讲清「需要谁」就够了。
_SELF_HANDOFF_AUTO = (
    "需要别人配合时（包括用户明确要求「建群」「叫上某某」时），把「需要谁、为什么、"
    "要他做什么」讲清楚就够了 —— 平台会据此建群并把人拉齐，这一步不需要你动手。"
)

# 自动建群关着（默认）：转手要用户自己开口才成立，所以这段的重点从「怎么转」改成
# 「先自己做到底」。不写这一段的话，助手会照旧建议「我去拉个数据分析师」，而平台
# 并不会照办 —— 用户等来的是一句不会兑现的承诺。
_SELF_HANDOFF_MANUAL = (
    "这个平台**关闭了自动组建群聊**：没有用户开口要求，平台不会替他拉人建群。"
    "所以这件事默认就该由你做完 —— 用你的沙箱、工具和技能做到你能做到的程度，"
    "而不是转头建议「交给某某更合适」。确实碰到你拿不到的东西（对方的内部系统、"
    "需要专门凭证或专业工具的活）时，说明卡在哪、需要谁、他要做什么，并告诉用户"
    "「你说一句要不要找人来做，我就把人拉齐」—— 由他决定要不要转手，不要替他决定。"
)


def _self_platform_rules(auto_group: bool) -> str:
    """通用助手自己执行这一轮时额外收到的平台约束。

    两段：前一段（不许走旁路联系同事）与开关无关，后一段随开关换说法。
    """
    tail = _SELF_HANDOFF_AUTO if auto_group else _SELF_HANDOFF_MANUAL
    return _SELF_NO_SIDE_CHANNEL + tail + "\n\n"


async def _run_self(
    db: AsyncSession,
    *,
    run: DispatchRun,
    emitter: AgentEventEmitter,
    objective: str,
    reason: str,
    assistant,
    auto_group: bool,
    attachments_text: str = "",
    approval_level: str = "",
    emit_plan: bool = True,
) -> AsyncIterator[str]:
    """通用助手自己把这一轮做完 —— 不建群、不拉人，正文直接落在这条单聊里。

    走的是与委派**完全相同**的执行链路（``_execute`` → ``_delegate_one``），只是
    「被委派者」是通用助手本人：因此它照样有沙箱、工具、产物识别与交付核查，父流
    里也照样能看到思考折叠与工具卡。``run.workspace_id`` 此刻还是 None（建群已
    后移到 delegate 分支之后），群聊那一路的副作用天然全部跳过。

    ``as_self=True`` 只影响**呈现**：不发 handoff（「通用助手转交给通用助手」是
    句废话），不套「委派」那层工具卡外壳，改把它自己的工具事件直接摆到父流上。

    *assistant* 为 None（还没下发完 / 不在 running）时退回 ``_system_fallback``
    的两档兜底 —— 用户不该因为平台自己的部署状态而空手而归。

    *auto_group* 只影响发给它的平台约束措辞（``_self_platform_rules``）：平台关掉
    自动建群时，「讲清需要谁，平台会拉齐」这句话不再成立，得换成「先自己做到底，
    要转手让用户开口」。
    """
    if assistant is not None:
        async for sse in _execute(
            db, run=run, emitter=emitter, objective=objective,
            target_ids=[assistant.id],
            candidates=[_assistant_candidate(assistant)],
            as_self=True,
            extra_context=_self_platform_rules(auto_group) + attachments_text,
            approval_level=approval_level,
            emit_plan=emit_plan,
        ):
            yield sse
        return

    logger.info(
        "dispatch: run %s has no ready general assistant, falling back", run.id,
    )
    if emit_plan:
        yield await emitter.plan_updated(
            _plan_steps(running=_STEP_EXECUTE, done={_STEP_RECALL, _STEP_DECIDE}),
        )
        yield await emitter.step_started(_STEP_EXECUTE)
    async for sse in _system_fallback(
        db, run=run, emitter=emitter, objective=objective, reason=reason,
    ):
        yield sse


async def resume(
    db: AsyncSession,
    *,
    user: User,
    run: DispatchRun,
    target_ids: list[str],
    note: str = "",
    approval_level: str = "",
) -> AsyncIterator[str]:
    """建群方案确认之后：建群、拉人、执行。``target_ids`` 可能是用户改选过的。

    建群在这里而不是 ``start()``，因为它有副作用（新建办公室、把人拉进来、以用户
    身份发首条群消息），得等方案被确认（用户点了，或前端倒计时替他点了）。

    *note* 是方案卡上「补充说明」里填的话。
    """
    session = await db.get(WorkbenchSession, run.session_id)
    if session is None:
        async for sse in _fail(
            db, run, None, "任务会话已不存在",
            message_key="errors.dispatch.session_gone",
        ):
            yield sse
        return

    top = await _load_top_run(db, run.id)
    if top is None:
        # 顶层 run 丢了（极端情况：确认前 run 被清理），新建一条继续，
        # 而不是把用户卡在确认门上
        emitter = AgentEventEmitter(
            db=db, session_id=run.session_id, user_id=user.id, instance_id=None,
            model=DISPATCHER_MODEL, goal=run.objective, dispatch_run_id=run.id,
            trigger=RunTrigger.DISPATCH.value,
        )
        yield await emitter.start()
    else:
        emitter = await AgentEventEmitter.for_existing_run(db, top)
        agent_run_registry.register(emitter.run_id)
        yield await emitter.run_resumed()

    # 用户改选后要重算候选，才能拿到成员的定位提示；召回失败不阻断执行
    project = await _session_project(db, run.session_id)
    try:
        candidates = await matcher.recall_candidates(
            db, user.id, run.objective, project=project,
        )
    except Exception as exc:  # noqa: BLE001 — 提示是增强项
        logger.warning("dispatch: recall on resume failed: %s", exc)
        candidates = []

    try:
        # 建群：方案已经确认，现在才有群。已经有群时不重复建（用户在同一轮里
        # 又点了一次确认，或这是「换人」后的第二次 resume）。
        if not run.workspace_id:
            await _open_group(
                db, run=run, user_id=user.id, target_ids=target_ids,
                candidates=candidates, note=note,
            )

        async for sse in _execute(
            db, run=run, emitter=emitter,
            objective=run.objective, target_ids=target_ids, candidates=candidates,
            approval_level=approval_level,
        ):
            yield sse
    except asyncio.CancelledError:
        run.state = DispatchState.cancelled
        await db.commit()
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error("dispatch: resume %s failed: %s", run.id, exc, exc_info=True)
        async for sse in _fail(
            db, run, emitter, "执行没能完成，可以重试",
            message_key="errors.dispatch.failed",
        ):
            yield sse
    finally:
        # 与 start 同理：确认后这一段才产出正文，历史记录挂在同一条顶层 run 上，
        # 前端按 run_id 去重，多写一条不会渲染成两轮。
        await _persist_turn(session, emitter.run_id, run.summary or "")
        await _drop_empty_workspace(db, run)


# 用户在方案卡上选了「先不建群，你继续帮我理一理」时，给通用助手的交代。
_NO_GROUP_REASON = "用户希望先不建群，由你继续把这件事理清楚。"

# 用户在群里点了「退回单聊继续」时，群里留下的最后一句。群不删，但得让群里的
# 人知道为什么没下文了 —— 否则那就是一个建完就被抛下的群。
_HANDOFF_BACK_NOTE = (
    "用户已把这件事拿回单聊继续，本轮群协作到此为止。"
    "群和这里的记录都保留，后续如果还需要各位，用户会在群里再说。"
)


async def run_without_group(
    db: AsyncSession,
    *,
    user: User,
    run: DispatchRun,
    approval_level: str = "",
) -> AsyncIterator[str]:
    """方案卡被否决：不建群，改由通用助手自己把这一轮做完。

    卡上那句是「先不建群，你继续帮我理一理」—— 用户要的是助手接着说，不是把
    任务取消掉。所以这里不能置 ``cancelled`` 后走人，得真的产出一段回复；
    ``cancelled`` 留给用户主动放弃整件事。

    走的就是 ``start()`` 里 self 分支那条路（``_run_self``），因此 ``workspace_id``
    仍是 None，群聊那一路的副作用天然全部跳过。
    """
    session = await db.get(WorkbenchSession, run.session_id)
    if session is None:
        async for sse in _fail(
            db, run, None, "任务会话已不存在",
            message_key="errors.dispatch.session_gone",
        ):
            yield sse
        return

    top = await _load_top_run(db, run.id)
    if top is None:
        emitter = AgentEventEmitter(
            db=db, session_id=run.session_id, user_id=user.id, instance_id=None,
            model=DISPATCHER_MODEL, goal=run.objective, dispatch_run_id=run.id,
            trigger=RunTrigger.DISPATCH.value,
        )
        yield await emitter.start()
    else:
        emitter = await AgentEventEmitter.for_existing_run(db, top)
        agent_run_registry.register(emitter.run_id)
        yield await emitter.run_resumed()

    run.state = DispatchState.delegating
    await db.commit()
    yield sse_dispatch({"type": "self_takeover", "dispatch_run_id": run.id})

    try:
        async for sse in _run_self(
            db, run=run, emitter=emitter, objective=run.objective,
            reason=_NO_GROUP_REASON, assistant=await _ready_assistant(db),
            auto_group=await dispatch_settings.auto_group_enabled(db),
            approval_level=approval_level,
        ):
            yield sse
    except asyncio.CancelledError:
        run.state = DispatchState.cancelled
        await db.commit()
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "dispatch: run %s self takeover failed: %s", run.id, exc, exc_info=True,
        )
        async for sse in _fail(
            db, run, emitter, "执行没能完成，可以重试",
            message_key="errors.dispatch.failed",
        ):
            yield sse
    finally:
        await _persist_turn(session, emitter.run_id, run.summary or "")


async def hand_back_to_chat(db: AsyncSession, run: DispatchRun) -> None:
    """群已经建好之后用户点了「退回单聊继续」。

    **群保留不删**（已决策 §7-5）：它已经有首条消息与成员，删掉等于毁掉一段可
    回溯的记录。留下的群走「N 天无消息自动归档」的常规清理，不做特殊处置。

    这一轮标成 ``abandoned`` 而不是 ``cancelled``：事情没被取消，只是不再靠这群
    人办。用户接着在单聊里说的话会开新的一轮，那一轮由 planner 重新判断 —— 不
    强行钉死成 self，用户完全可能是想换一批人。

    还在跑就先发取消信号，不然委派会继续往一个用户已经离开的群里灌结果。
    """
    if run.state not in TERMINAL_STATES:
        top = await _load_top_run(db, run.id)
        if top is not None:
            agent_run_registry.signal_cancel(top.id)
    await _dispatcher_say(db, run.workspace_id, _HANDOFF_BACK_NOTE)
    run.state = DispatchState.abandoned
    await db.commit()


async def cancel_group_runs(db: AsyncSession, workspace_id: str) -> int:
    """停掉挂在这个群上、还没走完的调度委派，返回发出信号的条数。

    用户在群聊输入框按停止，他要停的是「这个群里正在干的活」。群里同时可能有两
    类在途执行：一类是群消息扇出的隧道投递（登记在 ``workspace_delivery_registry``），
    另一类就是这里 —— 委派挂在 ``DispatchRun`` 上跑。只停前者的话，调度这一路会
    接着把结果灌进群里，用户看着像没停住。

    与 ``hand_back_to_chat`` 的区别是不改会话去向：用户还在群里，只是这一轮不跑
    了。状态也不在这里写 —— 正在跑的那个协程收到信号后自己落 ``cancelled``
    （见 ``_execute`` 尾部），两个 session 抢着写同一行没有好处。
    """
    runs = (await db.execute(
        select(DispatchRun).where(
            DispatchRun.workspace_id == workspace_id,
            DispatchRun.state.notin_([s.value for s in TERMINAL_STATES]),
            DispatchRun.deleted_at.is_(None),
        )
    )).scalars().all()
    signalled = 0
    for run in runs:
        top = await _load_top_run(db, run.id)
        if top is not None and agent_run_registry.signal_cancel(top.id):
            signalled += 1
    if signalled:
        logger.info(
            "dispatch: cancelled %d run(s) on user stop in workspace %s",
            signalled, workspace_id,
        )
    return signalled


async def _execute(
    db: AsyncSession,
    *,
    run: DispatchRun,
    emitter: AgentEventEmitter,
    objective: str,
    target_ids: list[str],
    candidates: list[matcher.Candidate],
    as_self: bool = False,
    extra_context: str = "",
    approval_level: str = "",
    emit_plan: bool = True,
) -> AsyncIterator[str]:
    """逐个委派并汇总。``target_ids`` 已过权限校验。

    *as_self* 表示这一轮的执行者就是通用助手本人（``_run_self``）。它只改变呈现
    （不发 handoff、不套委派工具卡），执行、核查、产物识别与兜底一律照旧。

    *extra_context* 会并进每位执行者的上下文（附件清单、平台约束这类每轮都要说
    一遍的话）；*approval_level* 是用户选的工具审批档位，原样透传给引擎。

    *emit_plan* 为 False 时不发那条「召回 / 决策 / 执行」的三步计划。关掉分诊之后
    前两步根本没跑，再把它们标成「已完成」就是在骗用户。
    """
    targets = target_ids[:GROUP_MEMBER_MAX]
    by_id = {c.instance_id: c for c in candidates}
    solo = len(targets) == 1

    run.state = DispatchState.delegating
    run.actions = []
    await db.commit()

    if emit_plan:
        yield await emitter.plan_updated(
            _plan_steps(running=_STEP_EXECUTE, done={_STEP_RECALL, _STEP_DECIDE}),
        )
        yield await emitter.step_started(_STEP_EXECUTE)

    # 群已在 start() 里建好（只有壳），这里逐个把人请进来。到这一步才通知前端
    # 切到群聊视图 —— 之前的路径都可能以「没有人执行」收场，那种群会被收走。
    # 取不到群就退化为原有单聊模式，委派照常跑。
    ws_id = run.workspace_id
    if ws_id:
        yield sse_dispatch({
            "type": "workspace_ready", "dispatch_run_id": run.id,
            "workspace_id": ws_id,
        })

    cancel_event = agent_run_registry.cancel_event(emitter.run_id)
    deadline = time.monotonic() + TOTAL_BUDGET_S
    actions: list[dict] = []
    budget = {"input_tokens": 0, "output_tokens": 0, "delegations": 0}
    # 撞了会话 token 上限。委派与委派之间是我们进程内唯一真正落在「模型请求之间」
    # 的检查点 —— 单个员工 run 的内部我们看不见增量用量，卡不进去。
    budget_reached = False

    for index, instance_id in enumerate(targets):
        candidate = by_id.get(instance_id)
        name = candidate.name if candidate else instance_id
        remaining = deadline - time.monotonic()
        if remaining <= 1.0:
            actions.append({
                "kind": "delegate", "instance_id": instance_id, "agent": name,
                "status": "skipped", "error": "整体时间预算已用完",
            })
            yield sse_dispatch({
                "type": "delegated", "dispatch_run_id": run.id, "agent": name,
                "instance_id": instance_id, "status": "skipped",
            })
            continue

        # 上一位员工的 run 已经 finalize 过，用量落在 AgentRun 上，聚合查得到。
        # 与时间预算同形：剩下的人标 skipped 而不是静默丢掉，用户要看得见谁没派。
        if (await session_budget.session_budget_status_by_id(db, run.session_id)).exhausted:
            budget_reached = True
            actions.append({
                "kind": "delegate", "instance_id": instance_id, "agent": name,
                "status": "skipped", "error": "token 预算已用尽",
            })
            yield sse_dispatch({
                "type": "delegated", "dispatch_run_id": run.id, "agent": name,
                "instance_id": instance_id, "status": "skipped",
            })
            continue

        async for sse in _delegate_one(
            db, run=run, emitter=emitter, index=index, instance_id=instance_id,
            candidate=candidate, objective=objective, solo=solo,
            idle_timeout_s=PER_DELEGATION_IDLE_TIMEOUT_S,
            cancel_event=cancel_event, actions=actions, budget=budget,
            as_self=as_self, extra_context=extra_context,
            approval_level=approval_level,
        ):
            yield sse

        # 每次委派后落盘一次：流中途断掉时已完成的部分不该丢
        run.actions = list(actions)
        run.budget_used = dict(budget)
        await db.commit()

        if cancel_event is not None and cancel_event.is_set():
            break

        # 通用助手核查这一份交付，不合格就让他补做（自身也会落盘）。
        # self 分支同样过核查 —— 自己做不代表可以少一道验收。
        async for sse in _followup_rounds(
            db, run=run, emitter=emitter, index=index, instance_id=instance_id,
            candidate=candidate, objective=objective, solo=solo,
            deadline=deadline, cancel_event=cancel_event,
            actions=actions, budget=budget, as_self=as_self,
            extra_context=extra_context, approval_level=approval_level,
        ):
            yield sse

        if cancel_event is not None and cancel_event.is_set():
            break

    run.actions = list(actions)
    run.budget_used = dict(budget)
    await db.commit()

    if cancel_event is not None and cancel_event.is_set():
        run.state = DispatchState.cancelled
        await db.commit()
        yield await emitter.step_completed(
            _STEP_EXECUTE, status=StepStatus.FAILED, summary="已取消",
        )
        yield await emitter.run_aborted()
        yield sse_dispatch({"type": "cancelled", "dispatch_run_id": run.id})
        return

    delivered = [a for a in actions if a.get("status") == DelegationStatus.ok.value]

    # ── 自动换人一次 ──────────────────────────────────
    # 定下来的人全军覆没时，按相关度换一位没派过的候选再来一轮。用户不该为平台
    # 选错人买单，更不该被丢回一张点选卡。只换一次：再多就把等待时间拖到不可控，
    # 剩下的交给平台兜底。self 分支只有通用助手一个候选，standby 恒为 None，
    # 直接落到下面的 _system_fallback。
    if not delivered:
        standby = next(
            (c for c in candidates if c.instance_id not in targets), None,
        )
        remaining = deadline - time.monotonic()
        # 已经撞了 token 上限就不再换人重试：换人是「平台选错了人」的补偿，
        # 不是绕过预算的口子。
        if standby is not None and remaining > _RETRY_MIN_BUDGET_S and not budget_reached:
            logger.info(
                "dispatch: run %s all targets failed, retrying with %s",
                run.id, standby.instance_id,
            )
            async for sse in _delegate_one(
                db, run=run, emitter=emitter, index=len(targets),
                instance_id=standby.instance_id, candidate=standby,
                objective=objective, solo=True,
                idle_timeout_s=PER_DELEGATION_IDLE_TIMEOUT_S,
                cancel_event=cancel_event, actions=actions, budget=budget,
                as_self=as_self, extra_context=extra_context,
                approval_level=approval_level,
            ):
                yield sse
            run.actions = list(actions)
            run.budget_used = dict(budget)
            await db.commit()
            delivered = [
                a for a in actions if a.get("status") == DelegationStatus.ok.value
            ]
            if delivered:
                # 这一轮是按单人跑的，正文已直传父流，汇总环节要照单人处置
                solo = True

        if cancel_event is not None and cancel_event.is_set():
            run.state = DispatchState.cancelled
            await db.commit()
            yield await emitter.step_completed(
                _STEP_EXECUTE, status=StepStatus.FAILED, summary="已取消",
            )
            yield await emitter.run_aborted()
            yield sse_dispatch({"type": "cancelled", "dispatch_run_id": run.id})
            return

    # 换人也没换来结果：由平台自己作答收尾，不把失败甩回给用户。
    # 撞了预算也走这条 —— 它是这一轮的**结算**（一次有 max_tokens 上界的纯文本
    # 作答），不放行的话用户拿到的是一条什么都没有的死流。
    if not delivered:
        async for sse in _system_fallback(
            db, run=run, emitter=emitter,
            objective=objective, reason=_no_delivery_message(actions),
            actions=actions, budget=budget,
            stop_reason=(
                StopReason.BUDGET_REACHED if budget_reached else StopReason.END_TURN
            ),
        ):
            yield sse
        return

    # ── 汇总 ──────────────────────────────────────────
    # 从所有已交付结果中聚合文件附件，用于通用助手总结消息。追问轮会把同一个
    # 文件再登记一次（emitted_paths 是单次委派内的去重），按路径收敛。
    all_file_attachments: list[dict] = []
    seen_artifact_keys: set[str] = set()
    for a in delivered:
        for fa in a.get("file_attachments") or []:
            key = str(fa.get("path") or fa.get("url") or fa.get("name") or "")
            if not key or key in seen_artifact_keys:
                continue
            seen_artifact_keys.add(key)
            all_file_attachments.append(fa)

    if solo:
        # 单人时正文已经边流边发到父流上了，不再重复一遍。多轮追问时父流上是几段
        # 依次接上的正文，summary 也要按同样的顺序拼全，不能只留第一轮。
        summary = "\n\n".join(
            a["text"].strip() for a in delivered if (a.get("text") or "").strip()
        )
    else:
        run.state = DispatchState.summarizing
        await db.commit()
        summary = await _summarize(db, objective, delivered)
        for chunk in _chunks(summary):
            yield await emitter.message_delta(chunk)

    run.summary = summary
    run.state = DispatchState.done
    await db.commit()

    # 有群时，通用助手以任务负责人身份发出最终总结消息。
    # Solo 任务时员工原文已在 _delegate_one 中录入，这里录入通用助手的收尾确认；
    # 多人任务时录入汇总正文。两种情况都附带文件附件提供集中下载入口。
    if solo:
        agent_name = delivered[0].get("agent", "AI 员工") if delivered else "AI 员工"
        if all_file_attachments:
            file_names = ", ".join(fa.get("name", "") for fa in all_file_attachments)
            closing = (
                f"任务已完成。{agent_name} 生成的文件（{file_names}）"
                "可在下方下载。如需修改，可以在群里 @他继续。"
            )
        else:
            closing = f"任务已完成。如需修改，可以在群里 @{agent_name} 继续。"
    else:
        # 多人任务：汇总正文已由 LLM 生成，直接使用。
        closing = summary
    await _dispatcher_say(
        db, run.workspace_id, closing, attachments=all_file_attachments or None,
    )

    yield await emitter.step_completed(
        _STEP_EXECUTE, status=StepStatus.DONE,
        summary="已完成" if as_self else f"{len(delivered)} 位员工完成",
    )
    yield await emitter.run_completed(
        input_tokens=budget["input_tokens"],
        output_tokens=budget["output_tokens"],
        # 中途撞了上限就如实记 budget_reached：已交付的部分照常保留，但这一轮
        # 不是「答完了」——还有人没派出去，UI 要能说清为什么。
        stop_reason=(
            StopReason.BUDGET_REACHED if budget_reached else StopReason.END_TURN
        ),
    )
    yield sse_dispatch({
        "type": "done", "dispatch_run_id": run.id,
        "actions": actions, "budget_used": budget,
        "budget_reached": budget_reached,
    })


async def _delegate_one(
    db: AsyncSession,
    *,
    run: DispatchRun,
    emitter: AgentEventEmitter,
    index: int,
    instance_id: str,
    candidate: matcher.Candidate | None,
    objective: str,
    solo: bool,
    idle_timeout_s: float,
    cancel_event: asyncio.Event | None,
    actions: list[dict],
    budget: dict[str, int],
    extra_context: str = "",
    as_self: bool = False,
    approval_level: str = "",
) -> AsyncIterator[str]:
    """委派给一位员工，把过程转成父流事件 + 子 run 落库。

    *as_self* 时被委派者就是通用助手本人（``_run_self``），父流的**呈现**要按
    「它自己在干活」来：不发 handoff（自己转交给自己是句废话），不套「委派」那层
    工具卡外壳，改把它的工具事件直接摆上父流。只有一个执行者，子 run 的 call_id
    不会与别人撞 —— 多人委派时会撞，那才是父流不转子工具事件的原因。
    """
    name = candidate.name if candidate else instance_id
    call_id = f"delegate-{index}-{uuid.uuid4().hex[:8]}"

    # 项目内会话：委派前二次校验实例在项目作用域内（防候选池过滤遗漏/用户改选）
    project = await _session_project(db, run.session_id)
    if project is not None:
        from app.models.instance import Instance
        from app.services.project_scope import instance_scope_clause

        allowed = await db.scalar(
            select(Instance.id).where(
                Instance.id == instance_id,
                Instance.deleted_at.is_(None),
                instance_scope_clause(project),
            )
        )
        if allowed is None:
            actions.append({
                "kind": "delegate", "instance_id": instance_id, "agent": name,
                "status": "forbidden", "error": "该员工不在当前项目内",
            })
            yield sse_dispatch({
                "type": "delegated", "dispatch_run_id": run.id, "agent": name,
                "instance_id": instance_id, "status": "forbidden",
            })
            return

    # 产物识别的落点。每位员工的 runtime 可能不同（openclaw / qwenpaw 的
    # workspace 根不一样），ws_rel 要按自己的实例算。取不到实例时 inst 为 None，
    # 快照与探测都会自行降级。
    from app.models.instance import Instance
    from app.services.runtime.registries.runtime_registry import (
        workspace_rel_for_runtime,
    )

    inst = await db.get(Instance, instance_id)
    ws_rel = workspace_rel_for_runtime(
        inst.runtime if inst else None, inst.agent_key if inst else None,
    )
    # ws_id 下面的群聊侧效果与 sink() 也用到，在此统一定义。
    ws_id = run.workspace_id
    # 有群就把产物统一到群组目录 —— 用户后续在群里 @ 员工走的是常规链路
    # （tunnel/adapter._do_deliver），那条路只认 group/{workspace_id}/。两条链路
    # 各写各的目录，同一个群里的产物就只有一半能被识别出来。没建成群时降级回
    # 会话目录。
    artifact_root = (
        group_root_rel(ws_rel, ws_id) if ws_id else f"{ws_rel}/{run.session_id}"
    )
    pre_snapshot = await snapshot_sandbox_files(inst, db, artifact_root)
    # 兜底基线：agent 常无视目录约定直接写在 workspace 根（"我在项目根目录下
    # 创建了 X"）。约定目录 diff 空手而归时用它捞回这些文件。
    pre_root_snapshot = await snapshot_sandbox_files(
        inst, db, ws_rel, max_depth=_ROOT_SWEEP_DEPTH, skip_dir=_skip_root_sweep_dir,
    )

    child = AgentEventEmitter(
        db=db, session_id=run.session_id, user_id=run.user_id,
        instance_id=instance_id, model="", goal=objective,
        parent_run_id=emitter.run_id, dispatch_run_id=run.id,
        trigger=RunTrigger.DISPATCH.value,
    )
    # 子 run 的事件只落库，SSE 编码丢弃（见模块文档）
    await child.start()

    if not as_self:
        yield await emitter.agent_handoff(
            from_agent=DISPATCHER, to_agent=name,
            reason=candidate.description if candidate else None,
        )
        yield await emitter.tool_invoked(
            call_id=call_id, name=DELEGATE_TOOL, source=ToolSource.BUILTIN,
            args={
                "agent": name, "instance_id": instance_id,
                "child_run_id": child.run_id, "subtask": objective,
            },
        )
    yield sse_dispatch({
        "type": "delegating", "dispatch_run_id": run.id, "agent": name,
        "instance_id": instance_id, "child_run_id": child.run_id,
    })

    # 群聊侧效果：请人进群 -> 通用助手发出任务分派 -> 广播 agent:typing。
    # 顺序即用户看到的协作时间线，别打乱。
    if ws_id:
        from app.api.workspaces import broadcast_event  # noqa: F401 — sink() 中使用

        await _invite_member(db, ws_id, instance_id, run.user_id)
        await _dispatcher_say(
            db, ws_id, _assignment_message(name, objective, candidate, solo),
        )
        try:
            broadcast_event(ws_id, "agent:typing", {
                "instance_id": instance_id,
                "agent_name": name,
            })
        except Exception as exc:  # noqa: BLE001 — 群聊增强项不阻塞委派
            logger.warning(
                "dispatch: broadcast typing to workspace %s failed: %s", ws_id, exc,
            )

    # 群上下文要在人已入群、任务分派已落库之后取，员工才能在成员表和消息里
    # 看见自己和这一轮的分派。
    group_context = await _group_context_prompt(
        db, workspace_id=ws_id, instance_id=instance_id, agent_name=name,
    ) if ws_id else ""

    # 父流事件要在委派进行中实时发出，但只能从生成器 yield —— 回调把 SSE 推进
    # 队列，这里边跑边排空。
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    child_tool_started: dict[str, float] = {}
    # 工具级写文件检测：start 记下目标路径，result 成功时按 deliver 分流 —— 与
    # 工作台单聊同一套口径（见 api/portal/workbench.py 的 _artifact_for_pending）。
    pending_writes: dict[str, dict[str, Any]] = {}
    # 普通写文件工具的候选 {rel_path: size}，等委派收尾与快照 diff 一起过筛选，
    # 免得生成脚本、中间 json 直接冒充交付物。
    buffered: dict[str, int | None] = {}
    # 归一化路径 -> agent 给的原始路径。归一化按目录约定强行套前缀，agent 不守
    # 约定时那条路径探不到文件，收尾要按原始路径再兜一次。
    raw_by_path: dict[str, str] = {}
    emitted_paths: set[str] = set()
    # 收集本次委派生成的文件产物，用于附加到群聊消息的 attachments 字段。
    file_attachments: list[dict] = []

    async def _artifact_sse(rel_path: str, size: int | None) -> str:
        """登记一个产物：落到子 run（供下钻回放）并返回父流的 SSE。

        父流那份由调用方投递 —— 委派进行中只能经 queue 转出去（见上方注释），
        收尾阶段 queue 已经排空，得由生成器直接 yield。
        """
        emitted_paths.add(rel_path)
        if ws_id:
            # 群组目录的文件只能走群聊下载端点：/workbench/files/download 经
            # _resolve_session_path 按会话隔离校验，workspace 下非本会话的路径
            # 一律 403，群组目录正好落在那一档。
            artifact = build_group_file_artifact(
                ws_id, instance_id, rel_path, size,
            )
            attachment = build_group_file_attachment(
                ws_id, instance_id, rel_path, size,
            )
        else:
            artifact = build_file_artifact(
                run.session_id, rel_path, size, instance_id=instance_id,
            )
            attachment = {
                "type": "agent_file",
                "name": artifact.name,
                "size": size,
                "content_type": artifact.mime_type,
                "path": rel_path,
                "instance_id": instance_id,
                "url": artifact.url,
            }
        # 同步收集到 file_attachments，供群聊消息附件使用。
        file_attachments.append(attachment)
        await child.artifact_created(artifact)
        return await emitter.artifact_created(artifact)

    async def _handle_written_file(pending: dict[str, Any]) -> None:
        """写文件/交付工具成功后的处置。

        交付工具（send_file_to_user）探到文件确实存在就即时登记，让下载链接随工具
        结果实时出现；普通写文件只进缓冲，等收尾与快照 diff 一起过交付物筛选，
        免得生成脚本冒充交付物。与单聊的 _artifact_for_pending 同一套分流。
        """
        raw_path = pending["raw_path"]
        rel_path = (
            normalize_group_relpath(raw_path, ws_id, ws_rel) if ws_id
            else normalize_sandbox_relpath(raw_path, run.session_id, ws_rel)
        )
        if not rel_path or rel_path in emitted_paths:
            return
        raw_by_path.setdefault(rel_path, raw_path)
        if not pending.get("deliver"):
            buffered.setdefault(rel_path, pending["size"])
            return
        resolved, probed_size = await _resolve_written_path(rel_path)
        if resolved is None:
            logger.info("dispatch: skip artifact for missing file %s", rel_path)
            return
        queue.put_nowait(await _artifact_sse(
            resolved, probed_size if probed_size is not None else pending["size"],
        ))

    async def _resolve_written_path(
        rel_path: str,
    ) -> tuple[str | None, int | None]:
        """探测候选路径，返回 ``(真实路径, 大小)``；确认不存在时路径为 None。

        归一化把 agent 给的相对路径强行套进约定目录，而 agent 常直接写在
        workspace 根 —— 那条路径自然探不到。此时按它给的原始路径再探一次，
        命中就用真实位置登记，否则用户根本拿不到下载入口。
        """
        status, size = await probe_sandbox_file(inst, db, rel_path)
        if status != "missing":
            return rel_path, size
        raw_path = raw_by_path.get(rel_path)
        fallback = workspace_relpath(raw_path, ws_rel) if raw_path else None
        if not fallback or fallback == rel_path or fallback in emitted_paths:
            return None, None
        status, size = await probe_sandbox_file(inst, db, fallback)
        return (fallback, size) if status != "missing" else (None, None)

    async def sink(stream: str, data: dict) -> None:
        if stream == delegation.STREAM_TEXT:
            delta = str(data.get("delta") or "")
            if not delta:
                return
            await child.message_delta(delta)
            if solo:
                # 单人时对方的正文就是最终答案，直传父流
                queue.put_nowait(await emitter.message_delta(delta))
            if ws_id:
                broadcast_event(ws_id, "agent:chunk", {
                    "instance_id": instance_id,
                    "agent_name": name,
                    "content": delta,
                })
            return

        if stream == delegation.STREAM_THINKING:
            delta = str(data.get("delta") or data.get("text") or "")
            if not delta:
                return
            await child.thinking_delta(delta)
            if solo:
                queue.put_nowait(await emitter.thinking_delta(delta))
            if ws_id:
                broadcast_event(ws_id, "agent:thinking", {
                    "instance_id": instance_id,
                    "agent_name": name,
                    "content": delta,
                })
            return

        if stream == delegation.STREAM_TOOL:
            child_call_id = str(data.get("toolCallId") or "")
            if not child_call_id:
                return
            phase = data.get("phase")
            tool_name = str(data.get("name") or "tool")
            if phase == "start":
                child_tool_started[child_call_id] = time.monotonic()
                args = data.get("args")
                if not isinstance(args, dict):
                    args = {} if args is None else {"raw": args}
                lname = tool_name.lower()
                if lname in FILE_WRITE_TOOLS or lname in SEND_FILE_TOOLS:
                    raw_path = extract_file_path_arg(args)
                    if raw_path:
                        content = args.get("content")
                        pending_writes[child_call_id] = {
                            "raw_path": raw_path,
                            "size": (
                                len(content.encode("utf-8"))
                                if isinstance(content, str) else None
                            ),
                            "deliver": lname in SEND_FILE_TOOLS,
                        }
                tool_src = map_tool_source(tool_name, data.get("kind"))
                await child.tool_invoked(
                    call_id=child_call_id, name=tool_name,
                    source=tool_src, args=args,
                )
                if as_self:
                    # 通用助手自己在干活：父流就是它的流，工具卡直接摆上去，
                    # 不再套一层「委派」外壳
                    queue.put_nowait(await emitter.tool_invoked(
                        call_id=child_call_id, name=tool_name,
                        source=tool_src, args=args,
                    ))
                else:
                    # 父流不转子 run 的工具事件（call_id 会撞、也太吵），
                    # 只给一条进度让用户知道对方在干活
                    queue.put_nowait(await emitter.tool_progress(
                        call_id=call_id, message=f"{name} 正在使用 {tool_name}",
                    ))
                if ws_id:
                    broadcast_event(ws_id, "agent:tool", {
                        "instance_id": instance_id,
                        "agent_name": name,
                        "call_id": child_call_id,
                        "name": tool_name,
                        "arguments": json.dumps(args, ensure_ascii=False, default=str) if isinstance(args, dict) else None,
                    })
            elif phase == "result":
                started = child_tool_started.pop(child_call_id, None)
                result = data.get("result")
                is_error = data.get("isError") is True
                latency_ms = (
                    int((time.monotonic() - started) * 1000)
                    if started is not None else 0
                )
                await child.tool_completed(
                    call_id=child_call_id, ok=not is_error,
                    latency_ms=latency_ms,
                    result=result,
                    error=str(data.get("error") or "") if is_error else None,
                )
                if as_self:
                    queue.put_nowait(await emitter.tool_completed(
                        call_id=child_call_id, ok=not is_error,
                        latency_ms=latency_ms, result=result,
                        error=str(data.get("error") or "") if is_error else None,
                    ))
                if ws_id:
                    broadcast_event(ws_id, "agent:tool_result", {
                        "instance_id": instance_id,
                        "agent_name": name,
                        "call_id": child_call_id,
                        "ok": not is_error,
                        "result": result,
                        "error": str(data.get("error") or "") if is_error else None,
                    })
                # 产物登记的门槛比工具卡片的成败严一档：qwenpaw 链路失败不置错误
                # 位，只在输出文本里以 Error 开头（与单聊同一处置，见 workbench.py）。
                pending = pending_writes.pop(child_call_id, None)
                if pending and not is_error and qwenpaw_tool_result_ok(result):
                    await _handle_written_file(pending)
            return

        if stream == delegation.STREAM_PLAN:
            raw_steps = data.get("steps")
            if isinstance(raw_steps, list):
                steps = _child_plan_steps(raw_steps)
                if steps:
                    await child.plan_created(steps)

    task = asyncio.create_task(delegation.delegate(
        instance_id, objective,
        context=_member_context(
            candidate, solo,
            # 目录提示要与 artifact_root 说的是同一个地方，否则 agent 写在 A、
            # 平台去 B 找。
            group_dir_prompt(ws_rel, ws_id) if ws_id
            else session_dir_prompt(ws_rel, run.session_id),
            extra_context,
            group_context,
        ),
        workspace_id=run.workspace_id or "",
        # 按**会话**而不是按 run 分 key：同一条任务会话里的第二轮分派，员工那边接
        # 着上一轮的 agent session 继续，用户不用把已经说过的背景再讲一遍。按 run
        # 分则每轮都是一个失忆的新人。同一 run 内并发委派给不同实例互不影响 ——
        # key 是发给某个实例的，各自在自己那边开一条会话。
        session_key=f"dispatch-{run.session_id}",
        idle_timeout_s=idle_timeout_s,
        trace_id=run.id,
        approval_level=approval_level,
        on_event=sink,
        cancel_event=cancel_event,
    ))
    task.add_done_callback(lambda _: queue.put_nowait(None))

    while True:
        item = await queue.get()
        if item is None:
            break
        yield item

    result = await task

    budget["input_tokens"] += result.usage.get("input_tokens", 0)
    budget["output_tokens"] += result.usage.get("output_tokens", 0)
    budget["delegations"] += 1

    # ── 产物收尾 ──────────────────────────────────────
    # 快照 diff 兜住工具级检测看不到的文件生成方式（shell 里跑 python-docx、
    # pandoc 等）。筛选依据用这位员工自己的正文而不是最终汇总 —— 多人时汇总由
    # LLM 重写，很可能把文件名概括掉，那样交付物就全被判成中间产物了。
    if result.ok:
        try:
            changed: list[tuple[str, int, float]] = []
            post_snapshot = None
            if pre_snapshot is not None:
                post_snapshot = await snapshot_sandbox_files(inst, db, artifact_root)
                if post_snapshot is not None:
                    changed = diff_snapshot(pre_snapshot, post_snapshot)
            candidates = merge_artifact_candidates(
                changed, buffered, post_snapshot, time.time(),
            )
            if not candidates and pre_root_snapshot is not None:
                # 约定目录一无所获：agent 把文件写在了 workspace 根。浅扫一层把
                # 它们捞回来 —— 否则交付物在界面上等于不存在。
                post_root = await snapshot_sandbox_files(
                    inst, db, ws_rel,
                    max_depth=_ROOT_SWEEP_DEPTH, skip_dir=_skip_root_sweep_dir,
                )
                if post_root is not None:
                    candidates = merge_artifact_candidates(
                        diff_snapshot(pre_root_snapshot, post_root),
                        {}, post_root, time.time(),
                    )
            for rel_path, size in select_delivered_artifacts(candidates, result.text):
                if rel_path in emitted_paths:
                    continue
                resolved, probed_size = await _resolve_written_path(rel_path)
                if resolved is None:
                    logger.info(
                        "dispatch: skip artifact for missing file %s", rel_path,
                    )
                    continue
                yield await _artifact_sse(
                    resolved, probed_size if probed_size is not None else size,
                )
        except Exception as exc:  # noqa: BLE001 — 产物是增强项，不能拖垮编排
            logger.warning(
                "dispatch: artifact sweep failed for instance %s: %s",
                instance_id, exc, exc_info=True,
            )

    if result.ok:
        await child.run_completed(
            input_tokens=result.usage.get("input_tokens", 0),
            output_tokens=result.usage.get("output_tokens", 0),
            cached_tokens=result.usage.get("cached_tokens", 0),
        )
    elif result.status is DelegationStatus.cancelled:
        await child.run_aborted()
    else:
        await child.run_error(result.error or result.status.value, retryable=True)

    # 群聊：录入 agent 回复并广播 agent:done/agent:error，
    # 让 GroupChatView 在流式气泡完成后 refetch 到落库消息。
    # 消息录入与 done/error 广播解耦：录入失败不阻塞完成事件，避免前端永远显示 "..."。
    if ws_id:
        from app.api.workspaces import broadcast_event
        # 1. 消息录入（可能失败，不阻塞 done/error 广播）
        try:
            if result.ok and result.text.strip():
                from app.services import workspace_message_service as msg_service
                await msg_service.record_message(
                    db,
                    workspace_id=ws_id,
                    # 与群聊/协作链路一致用 "agent"：record_message 只对 agent 类
                    # 消息剥离 <think> 块，用 assistant 会让思考文本混进正文。
                    sender_type="agent",
                    sender_id=instance_id,
                    sender_name=name,
                    content=result.text,
                    message_type="chat",
                    attachments=file_attachments or None,
                )
                broadcast_event(ws_id, "message:new", {"workspace_id": ws_id})
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "dispatch: record agent reply to workspace %s failed: %s",
                ws_id, exc,
            )

        # 2. 完成事件广播（不受消息录入影响）
        try:
            if result.ok:
                broadcast_event(ws_id, "agent:done", {
                    "instance_id": instance_id,
                    "agent_name": name,
                })
            else:
                broadcast_event(ws_id, "agent:error", {
                    "instance_id": instance_id,
                    "agent_name": name,
                    "error": (
                        "已取消" if result.status is DelegationStatus.cancelled
                        else (result.error or result.status.value)
                    ),
                })
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "dispatch: broadcast done/error to workspace %s failed: %s",
                ws_id, exc,
            )

    actions.append({
        "kind": "delegate", "instance_id": instance_id, "agent": name,
        "child_run_id": child.run_id, "status": result.status.value,
        "text": result.text, "error": result.error,
        "latency_ms": result.latency_ms, "truncated": result.truncated,
        "file_attachments": file_attachments,
    })

    if not as_self:
        yield await emitter.tool_completed(
            call_id=call_id, ok=result.ok, latency_ms=result.latency_ms,
            result={
                "agent": name, "child_run_id": child.run_id,
                "status": result.status.value,
                # 单人时正文已随 message.delta 发过，不再塞进工具结果里重复一份
                "text": "" if solo else result.text,
            },
            error=None if result.ok else (result.error or result.status.value),
        )
    yield sse_dispatch({
        "type": "delegated", "dispatch_run_id": run.id, "agent": name,
        "instance_id": instance_id, "child_run_id": child.run_id,
        "status": result.status.value, "latency_ms": result.latency_ms,
        "error": result.error,
    })


def _child_plan_steps(raw_steps: list) -> list[PlanStep]:
    steps: list[PlanStep] = []
    for i, s in enumerate(raw_steps):
        if isinstance(s, str):
            title = s
        elif isinstance(s, dict):
            title = s.get("title") or ""
        else:
            title = ""
        if title:
            steps.append(PlanStep(id=str(i), title=str(title)))
    return steps


def _no_candidate_reason(project) -> str:
    """一个候选都没召回时的口径。

    绝大多数情况是「没人开自动路由」而不是「组织里没有员工」—— 准入默认关闭，
    说成「没有可用的 AI 员工」会把用户引去建实例，白忙一场。
    """
    if project is not None:
        return "当前项目下还没有开启「参与自动路由」的 AI 员工"
    return "还没有 AI 员工开启「参与自动路由」，或都与这个任务不沾边"


def _no_delivery_message(actions: list[dict]) -> str:
    """按失败原因给具体提示 —— 「都失败了」帮不上用户任何忙。"""
    statuses = {a.get("status") for a in actions}
    if statuses == {DelegationStatus.offline.value}:
        return "选中的 AI 员工当前都不在线，稍后重试或换人"
    if DelegationStatus.timeout.value in statuses:
        return "任务执行超时，可以把目标拆小一些再试"
    if statuses == {DelegationStatus.empty.value}:
        return "AI 员工没有给出内容，可以把目标描述得更具体一些"
    return "没有员工给出可用结果，可以重试或换人"


def _chunks(text: str, size: int = 512) -> list[str]:
    """把汇总正文切成若干 delta —— 一条几千字的 message.delta 前端渲染会卡顿。"""
    return [text[i:i + size] for i in range(0, len(text), size)]


async def _summarize(
    db: AsyncSession, objective: str, delivered: list[dict],
) -> str:
    """把多位员工的答复合并成一份交付。LLM 不可用时退化为分段拼接。"""
    fallback = "\n\n".join(
        f"## {a['agent']}\n\n{a['text']}" for a in delivered
    )
    if len(delivered) == 1:
        return delivered[0]["text"]

    sections = "\n\n".join(
        f"【{a['agent']}】\n{a['text'][:_SUMMARY_EXCERPT_CHARS]}"
        for a in delivered
    )
    # 文件清单要显式给：汇总由 LLM 重写，不点名的话交付物在正文里就消失了，
    # 而附件恰恰是挂在这条汇总消息下面的。
    files = sorted({
        str(fa.get("name") or "")
        for a in delivered for fa in (a.get("file_attachments") or [])
        if fa.get("name")
    })
    files_section = f"\n\n本轮生成的文件：{', '.join(files)}" if files else ""
    merged = await llm_internal.chat_completion(
        db, _SUMMARY_SYSTEM_PROMPT,
        f"目标：\n{objective}\n\n各位员工的答复：\n{sections}{files_section}",
        temperature=0.3, max_tokens=_SUMMARY_MAX_TOKENS,
        timeout=_SUMMARY_TIMEOUT_S, purpose="dispatch_summary",
    )
    if merged and merged.strip():
        return merged.strip()
    logger.info("dispatch: summary LLM unavailable, falling back to concatenation")
    return fallback


async def _evaluate_delivery(
    db: AsyncSession, objective: str, action: dict,
    *, iteration: int, max_iterations: int,
) -> outcome_grader.Grade:
    """把一次委派的交付整理成 grader 的输入，返回评估结论。

    评的是**本轮登记的产物**（``file_attachments`` 就是产物识别的结果）加上答复
    正文，不是某个约定的 outputs 目录 —— 我们的产物识别走会话目录快照 diff。

    降级语义在 grader 里：LLM 不可用、超时、返回不可解析时按「已达成」放行，
    不能因为核查环节把用户已经拿到的结果卡在那里。
    """
    return await outcome_grader.grade(
        db,
        objective=objective,
        deliverable=outcome_grader.Deliverable(
            text=(action.get("text") or "").strip(),
            artifacts=tuple(
                outcome_grader.ArtifactRef(
                    name=str(fa.get("name") or ""),
                    mime_type=fa.get("content_type"),
                    size=fa.get("size"),
                )
                for fa in (action.get("file_attachments") or [])
            ),
        ),
        iteration=iteration,
        max_iterations=max_iterations,
        purpose="dispatch_evaluation",
    )


async def _followup_rounds(
    db: AsyncSession,
    *,
    run: DispatchRun,
    emitter: AgentEventEmitter,
    index: int,
    instance_id: str,
    candidate: matcher.Candidate | None,
    objective: str,
    solo: bool,
    deadline: float,
    cancel_event: asyncio.Event | None,
    actions: list[dict],
    budget: dict[str, int],
    as_self: bool = False,
    extra_context: str = "",
    approval_level: str = "",
) -> AsyncIterator[str]:
    """通用助手核查这位员工的交付，不合格就让他再补一轮。

    这是「协调」区别于「转发」的地方：派完就完等于把核查责任推给用户。追问走
    同一个 ``session_key``，引擎侧的会话历史是连着的 —— 员工记得自己上一轮做了
    什么，不必把上下文再喂一遍。

    迭代上限用尽时**多跑一次收尾确认轮**（``max_iterations_reached``，见
    :mod:`app.services.outcome_grader`）：让员工把「做到哪了、还差什么」交代
    清楚，那一轮不再评估。此前是轮次用完直接停手，用户拿到的是一份没人说过
    「还差什么」的半成品。

    时间预算不够、被取消、上一轮本身就失败时都直接退出：追问的前提是已经有一份
    能核查的交付。取消发生在评估活跃期间就是官方那个 ``interrupted``，这里不
    需要额外构造 —— 上层已经把整条 run 标成 cancelled。
    """
    for iteration in range(1, _MAX_GRADE_ITERATIONS + 1):
        if cancel_event is not None and cancel_event.is_set():
            return
        last = next(
            (a for a in reversed(actions) if a.get("instance_id") == instance_id),
            None,
        )
        if last is None or last.get("status") != DelegationStatus.ok.value:
            return
        remaining = deadline - time.monotonic()
        if remaining <= _RETRY_MIN_BUDGET_S:
            return
        verdict = await _evaluate_delivery(
            db, objective, last,
            iteration=iteration, max_iterations=_MAX_GRADE_ITERATIONS,
        )
        if verdict.done and not verdict.needs_closing_round:
            return
        instruction = (
            outcome_grader.closing_instruction(verdict)
            if verdict.needs_closing_round else verdict.instruction
        )
        logger.info(
            "dispatch: run %s follow-up %d/%d for instance %s (outcome=%s)",
            run.id, iteration, _MAX_GRADE_ITERATIONS, instance_id,
            verdict.result.value,
        )
        async for sse in _delegate_one(
            db, run=run, emitter=emitter, index=index,
            instance_id=instance_id, candidate=candidate,
            objective=instruction, solo=solo,
            idle_timeout_s=PER_DELEGATION_IDLE_TIMEOUT_S,
            cancel_event=cancel_event, actions=actions, budget=budget,
            as_self=as_self, extra_context=extra_context,
            approval_level=approval_level,
        ):
            yield sse
        run.actions = list(actions)
        run.budget_used = dict(budget)
        await db.commit()
        if verdict.needs_closing_round:
            return


async def _system_fallback(
    db: AsyncSession,
    *,
    run: DispatchRun,
    emitter: AgentEventEmitter,
    objective: str,
    reason: str,
    actions: list[dict] | None = None,
    budget: dict[str, int] | None = None,
    stop_reason: StopReason = StopReason.END_TURN,
) -> AsyncIterator[str]:
    """平台自己把这轮收掉 —— 派不出去、或派出去没结果时的最后兜底。

    调用方负责已经把 ``_STEP_EXECUTE`` 开起来（``step_started``），本函数只负责
    产出正文并把这一步和整条 run 收掉。

    **平台 LLM 纯文本作答**。它没有任何工具，所以 prompt 里明确要求交代能力边界。

    **唯一保留的失败路径**是连平台 LLM 也不可用：那时一句话都答不出来，只能如实
    告诉用户去配模型。
    """
    actions = actions if actions is not None else []
    budget = budget if budget is not None else {
        "input_tokens": 0, "output_tokens": 0, "delegations": 0,
    }

    # ── 平台 LLM 纯文本作答 ────────────────────
    text = await llm_internal.chat_completion(
        db, _FALLBACK_SYSTEM_PROMPT,
        f"用户的任务：\n{objective}\n\n没能派给 AI 员工的原因：{reason}",
        temperature=0.5, max_tokens=_FALLBACK_MAX_TOKENS,
        timeout=_FALLBACK_TIMEOUT_S, purpose="dispatch_fallback",
    )
    if not text or not text.strip():
        logger.warning(
            "dispatch: run %s fallback LLM unavailable (reason=%s)", run.id, reason,
        )
        yield await emitter.step_completed(
            _STEP_EXECUTE, status=StepStatus.FAILED, summary="平台模型不可用",
        )
        async for sse in _fail(
            db, run, emitter,
            "没有 AI 员工接下这个任务，平台也暂时无法直接作答。"
            "请管理员在组织设置里配置可用模型，或为合适的 AI 员工开启「参与自动路由」",
            message_key="errors.dispatch.no_platform_llm",
        ):
            yield sse
        return

    summary = text.strip()
    for chunk in _chunks(summary):
        yield await emitter.message_delta(chunk)

    run.summary = summary
    run.state = DispatchState.done
    await db.commit()

    # 群里已经有人在（委派全灭后走到这里）时，收尾也要落进群 —— 否则群聊停在
    # 「员工失败了」，通用助手的答复只有 dispatch 单聊那边看得到。
    await _dispatcher_say(db, run.workspace_id, summary)

    yield await emitter.step_completed(
        _STEP_EXECUTE, status=StepStatus.DONE, summary="由平台直接完成",
    )
    yield await emitter.run_completed(
        input_tokens=budget["input_tokens"],
        output_tokens=budget["output_tokens"],
        stop_reason=stop_reason,
    )
    yield sse_dispatch({
        "type": "done", "dispatch_run_id": run.id,
        "actions": actions, "budget_used": budget,
        "fallback": "platform_llm",
    })
