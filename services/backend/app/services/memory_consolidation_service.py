"""记忆整理作业 —— 对位 Managed Agents 的 Dreams（§2.17）。

**核心是「不改源、产新版」**：整理读记忆目录，产出一份**提案**存进
:class:`~app.models.memory_consolidation.MemoryConsolidation`，源文件一个字不动。
用户读完、比过，决定采纳时才写回记忆目录 —— 那一步走
``memory_service.write_memory_path``，照旧过只读闸、照旧落审计行。

这比 QwenPaw 引擎自带的 ``auto_dream`` 安全一个量级：那个是就地覆盖
``digest/summary.md``，整理坏了没有回头路，也没有可对比的旧版。

**采纳写到哪儿**：``memory/<今天>/consolidated-<时间戳>.md``，也就是**新增一个
记忆文件**，而不是覆盖 ``digest/summary.md``。两个原因：一是新增才谈得上「不改
源」；二是核过 ``memory_service.build_memory_context``——注入提示词的是
``read_memory_files`` 的条目与 ``digest.interests``，``digest/summary.md`` 的正文
**从来没进过提示词**（只在状态接口里露出）。写进 digest 等于整理完了不生效。

**整理用哪个模型**：``llm_internal`` 的平台默认模型，长文档超时。它一次性、无
状态、不经隧道 —— 整理不该由被整理的那个 agent 自己来做，理由和 outcome grader
用独立上下文是同一个（见 :mod:`app.services.outcome_grader`）。

**输入是记忆 + 若干会话**（P2-C-2，对位官方 Dreams 的「记忆库 + 1–100 个会话」）：
只看记忆目录会漏掉「这段时间实际发生了什么」——记忆是已经提炼过的结论，会话里才有
它当时为什么那么记。取的是这个员工最近的几条工作台会话。

**作业是异步的**：接口建一条 ``pending`` 记录就返回，真正的整理在后台跑。加了会话
输入之后 prompt 大了一个量级，同步等着会把请求挂在那里几十秒。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, ConflictError
from app.models.base import not_deleted
from app.models.instance import Instance
from app.models.memory_consolidation import ConsolidationStatus, MemoryConsolidation
from app.services import llm_internal, memory_service

logger = logging.getLogger(__name__)

#: 用户附加要求的长度上限，与官方 Dreams 的 ``instructions`` 同口径
INSTRUCTIONS_MAX = 4096
#: 一次整理最多读多少个记忆文件。官方 Dreams 的输入是 1–100 个会话，同量级
SOURCE_LIMIT = 100
#: 送进 prompt 的单条记忆正文上限
ENTRY_EXCERPT_CHARS = 2000
#: 一次整理最多参考几条会话。官方 Dreams 是 1–100，这里取偏小的默认值——
#: 会话正文比记忆条目长得多，取多了 prompt 会被历史淹没，整理反而抓不住重点。
SESSION_LIMIT = 20
#: 每条会话最多取几条消息（取最近的）
MESSAGES_PER_SESSION = 30
#: 送进 prompt 的单条消息上限
MESSAGE_EXCERPT_CHARS = 600

#: 后台作业的强引用，防止 ``asyncio.create_task`` 建的任务被 GC 掉。
_running: set[asyncio.Task] = set()
#: 整理产出的长度上限
_MAX_TOKENS = 4000

_TIMEOUT_S = llm_internal.LONG_TIMEOUT_S
"""长文档档：整理要独立写出一整份新版记忆，不是做个判断。

与其它调用点一样从 ``LLM_INTERNAL_TIMEOUT_S`` 派生，不写绝对秒数——写死的
后果是配置项调大了却一处没生效，而超时的表现是静默降级。
"""

_SYSTEM_PROMPT = (
    "你在整理一位 AI 员工的长期记忆。给你的是它这段时间攒下来的记忆条目，"
    "请合并成一份更好用的新版记忆。要求：\n"
    "- 同一件事的多条记录合并成一条，保留最新的状态；\n"
    "- 保留具体的事实：人名、路径、配置、决定与理由、还没做完的事；\n"
    "- 过期的、已经被后来的记录推翻的，删掉并在结尾单独说明删了什么；\n"
    "- 拿不准的一律保留 —— 记忆丢了是不可逆的，冗余只是啰嗦；\n"
    "- 不要编造原文里没有的信息；\n"
    "- 用中文，Markdown 组织，不要 emoji，不要一级标题。"
)


async def active_job(
    db: AsyncSession, instance_id: str,
) -> MemoryConsolidation | None:
    """这个实例上还在跑的整理作业。同一时刻只允许有一个。"""
    result = await db.execute(
        select(MemoryConsolidation)
        .where(
            MemoryConsolidation.instance_id == instance_id,
            MemoryConsolidation.status.in_(ConsolidationStatus.ACTIVE),
            not_deleted(MemoryConsolidation),
        )
        .order_by(MemoryConsolidation.created_at.desc())
        .limit(1),
    )
    return result.scalar_one_or_none()


async def list_jobs(
    db: AsyncSession, instance_id: str, *, limit: int = 20,
) -> list[MemoryConsolidation]:
    result = await db.execute(
        select(MemoryConsolidation)
        .where(
            MemoryConsolidation.instance_id == instance_id,
            not_deleted(MemoryConsolidation),
        )
        .order_by(MemoryConsolidation.created_at.desc())
        .limit(limit),
    )
    return list(result.scalars().all())


async def start(
    db: AsyncSession,
    instance: Instance,
    *,
    instructions: str = "",
    actor: str,
) -> MemoryConsolidation:
    """排一次整理，立刻返回 ``pending`` 的作业记录。**全程不写记忆目录。**

    真正的整理在后台跑（:func:`run_job`）：带上会话输入之后 prompt 大了一个量级，
    同步等着会把请求挂在那里几十秒。调用方拉 ``/memory/consolidations`` 看状态。
    """
    instructions = (instructions or "").strip()
    if len(instructions) > INSTRUCTIONS_MAX:
        raise BadRequestError(
            f"整理要求过长（上限 {INSTRUCTIONS_MAX} 字符）",
            "errors.memory.instructions_too_long",
        )
    existing = await active_job(db, instance.id)
    if existing is not None:
        raise ConflictError(
            "该 AI 员工已有一个整理作业在进行中",
            "errors.memory.consolidation_in_progress",
        )

    job = MemoryConsolidation(
        instance_id=instance.id,
        status=ConsolidationStatus.PENDING,
        instructions=instructions,
        actor=actor,
    )
    db.add(job)
    await db.commit()

    task = asyncio.create_task(run_job(job.id))
    _running.add(task)
    task.add_done_callback(_running.discard)
    return job


async def run_job(job_id: str) -> None:
    """后台跑一条整理作业。自带 DB 会话——请求那个早就关了。

    任何异常都要落成 ``failed`` 而不是让 task 静默死掉：不然作业会永远停在
    ``pending``，而 ``active_job`` 会因此拦住后续所有整理。
    """
    from app.core.deps import async_session_factory

    async with async_session_factory() as db:
        job = await db.get(MemoryConsolidation, job_id)
        if job is None or job.status != ConsolidationStatus.PENDING:
            return
        instance = await db.get(Instance, job.instance_id)
        if instance is None:
            await _finish(db, job, ConsolidationStatus.FAILED, error="实例已不存在")
            return
        job.status = ConsolidationStatus.RUNNING
        await db.commit()
        try:
            await _consolidate(db, job, instance)
        except Exception as e:  # noqa: BLE001
            logger.warning("记忆整理作业失败: job=%s error=%s", job_id, e, exc_info=True)
            await _finish(db, job, ConsolidationStatus.FAILED, error=str(e)[:500])


async def _consolidate(
    db: AsyncSession, job: MemoryConsolidation, instance: Instance,
) -> MemoryConsolidation:
    entries = await memory_service.read_memory_files(
        instance, db, limit=SOURCE_LIMIT,
    )
    job.source_manifest = [
        {
            "path": e.path,
            "hash": _hash(e.content),
            "size": len(e.content.encode("utf-8")),
        }
        for e in entries
    ]
    if not entries:
        return await _finish(db, job, ConsolidationStatus.FAILED, error="没有可整理的记忆")

    sessions = await _recent_sessions(db, instance.id)
    output = await llm_internal.chat_completion(
        db, _SYSTEM_PROMPT,
        _build_user_content(entries, job.instructions or "", sessions),
        temperature=0.3, max_tokens=_MAX_TOKENS,
        timeout=_TIMEOUT_S, purpose="memory_consolidation",
    )
    if not output or not output.strip():
        return await _finish(
            db, job, ConsolidationStatus.FAILED, error="平台模型不可用或未返回内容",
        )
    return await _finish(
        db, job, ConsolidationStatus.COMPLETED, output=output.strip(),
    )


async def _recent_sessions(
    db: AsyncSession, instance_id: str, *, limit: int = SESSION_LIMIT,
) -> list[tuple[str, list[str]]]:
    """这个员工最近的几条会话，每条返回 (标题, 若干条消息)。

    取不到就返回空——整理少了会话背景只是成色差一点，不该因此整条作业失败。
    """
    from app.models.workbench_session import WorkbenchSession
    from app.models.workspace_message import WorkspaceMessage

    try:
        sessions = list((await db.execute(
            select(WorkbenchSession)
            .where(
                WorkbenchSession.instance_id == instance_id,
                WorkbenchSession.conversation_id.is_not(None),
                not_deleted(WorkbenchSession),
            )
            .order_by(WorkbenchSession.updated_at.desc())
            .limit(max(1, min(100, limit)))
        )).scalars().all())

        out: list[tuple[str, list[str]]] = []
        for s in sessions:
            rows = list((await db.execute(
                select(WorkspaceMessage)
                .where(
                    WorkspaceMessage.conversation_id == s.conversation_id,
                    not_deleted(WorkspaceMessage),
                )
                .order_by(WorkspaceMessage.created_at.desc())
                .limit(MESSAGES_PER_SESSION)
            )).scalars().all())
            if not rows:
                continue
            texts = [
                f"{m.sender_name}: {(m.content or '')[:MESSAGE_EXCERPT_CHARS]}"
                for m in reversed(rows)
                if (m.content or "").strip()
            ]
            if texts:
                out.append((s.title or "未命名会话", texts))
        return out
    except Exception as e:  # noqa: BLE001
        logger.warning("读取会话上下文失败，整理只用记忆目录: %s", e)
        return []


async def adopt(
    db: AsyncSession,
    instance: Instance,
    job: MemoryConsolidation,
    *,
    actor: str,
) -> str:
    """采纳一份整理提案：写成一个**新的**记忆文件，返回它的路径。

    源文件不动 —— 采纳是加一条更好的记忆，不是把旧的删掉。旧条目要清理的话走
    redact，那是另一件事、另一条审计。

    只读实例不能采纳：``write_memory_path`` 第一句就是只读闸，这里不重复判断，
    免得两处口径分叉。
    """
    if job.status != ConsolidationStatus.COMPLETED:
        raise ConflictError(
            "只有整理成功的作业才能采纳", "errors.memory.consolidation_not_ready",
        )
    if job.adopted_at is not None:
        raise ConflictError(
            "该整理结果已经采纳过", "errors.memory.consolidation_already_adopted",
        )

    now = datetime.now(timezone.utc)
    ws_root = memory_service._workspace_root(instance)  # noqa: SLF001
    path = (
        f"{ws_root}/{memory_service.MEMORY_DIR}/{now.strftime('%Y-%m-%d')}"
        f"/consolidated-{now.strftime('%H%M%S')}.md"
    )
    await memory_service.write_memory_path(
        instance, db,
        path=path, content=job.output or "", actor=actor, source="manual",
    )
    job.adopted_at = now
    job.adopted_path = path
    await db.commit()
    return path


async def cancel(
    db: AsyncSession, job: MemoryConsolidation,
) -> MemoryConsolidation:
    """取消一个还没跑完的作业。已经结束的作业保持原状。

    后台那个 task 不去中断：它下一步只会把结果写进一条已经是 ``canceled`` 的记录，
    而 ``_finish`` 是最后写入方——真正要防的是「作业卡在 active 让后续整理排不进来」，
    改状态就够了。
    """
    if job.status not in ConsolidationStatus.ACTIVE:
        return job
    return await _finish(db, job, ConsolidationStatus.CANCELED)


async def _finish(
    db: AsyncSession,
    job: MemoryConsolidation,
    status: str,
    *,
    output: str | None = None,
    error: str | None = None,
) -> MemoryConsolidation:
    job.status = status
    job.output = output
    job.error = error
    job.finished_at = datetime.now(timezone.utc)
    await db.commit()
    return job


def _hash(content: str) -> str:
    return hashlib.sha256((content or "").encode("utf-8")).hexdigest()


def _build_user_content(
    entries: list, instructions: str,
    sessions: list[tuple[str, list[str]]] | None = None,
) -> str:
    lines: list[str] = []
    if instructions:
        lines += [f"用户对这次整理的额外要求：\n{instructions}", ""]
    lines.append(f"现有记忆条目（共 {len(entries)} 条，新的在前）：")
    for e in entries:
        date_str = (
            e.created_at.strftime("%Y-%m-%d") if getattr(e, "created_at", None)
            else "未知日期"
        )
        lines.append(
            f"\n## [{date_str}] {e.title or '无标题'}\n"
            f"{(e.content or '')[:ENTRY_EXCERPT_CHARS]}",
        )
    if sessions:
        lines.append(
            f"\n---\n以下是这段时间的 {len(sessions)} 条会话，"
            "用来判断哪些记忆已经过期、哪些还差一条：",
        )
        for title, texts in sessions:
            lines.append(f"\n## 会话：{title}\n" + "\n".join(texts))
    return "\n".join(lines)
