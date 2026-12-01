"""Outcome grader —— 把「做完了没有」变成可判定的。

对位 Managed Agents 的 outcome / rubric（见
``docs/Claude-Managed-Agents调研与借鉴分析.md`` §2.8）。三个关键设计点在这里：

**独立上下文窗口**。grader 走 :mod:`app.services.llm_internal` 的一次性推理，
不经隧道、不带会话历史 —— 它看不到主智能体是怎么想的，只看它交出来的东西。
共用一个上下文的话，评估会被实现选择带偏：员工说「按方案 B 做的」，评估就跟着
认为方案 B 是对的。

**不带任何工具**。``llm_internal`` 发的是纯 chat completion，没有 web 检索、
没有文件读写。评估只看产物，不去外面找依据 —— 这不是靠 prompt 劝住的，是链路
本身就没有那些工具。

**``max_iterations_reached`` 有一次收尾确认轮**。轮次用尽不等于静默停手：调用
方要用 :func:`closing_instruction` 再发一轮，让员工把「做到哪了、还差什么」交代
清楚，那一轮**不再评估**。原来的实现是轮次用完直接 return，用户拿到的是一份没人
说过「还差什么」的半成品。

**评的是本轮登记的产物**，不是某个 outputs 目录 —— 我们的产物识别走会话目录快照
diff（见 ``session_artifacts``），拿到的就是这一轮实际写出来的文件清单。

**降级语义沿用既有核查**：LLM 不可用、超时、返回不可解析时一律按「已达成」放行，
并把 ``degraded`` 置位。评估是增强项，不能因为它把用户已经拿到的结果卡在那里。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import llm_internal

logger = logging.getLogger(__name__)


class OutcomeResult(str, Enum):
    """评估结果五值，与官方 outcome 的取值一一对应。

    ``interrupted`` 不由 grader 产出 —— 它描述的是「评估还活着的时候整件事被中断
    了」，只有调用方知道。见 :func:`interrupted`。
    """

    #: 达成，收尾
    SATISFIED = "satisfied"
    #: 没达成，让员工再补一轮
    NEEDS_REVISION = "needs_revision"
    #: 轮次用尽。调用方跑一次收尾确认轮后收尾，不再评估
    MAX_ITERATIONS_REACHED = "max_iterations_reached"
    #: rubric 与交付物根本不是一回事（验收标准写错了、或挂到了别的任务上）
    FAILED = "failed"
    #: 评估活跃期间被中断
    INTERRUPTED = "interrupted"


#: 默认迭代上限，与官方 ``max_iterations`` 默认值一致
DEFAULT_MAX_ITERATIONS = 3
#: 迭代上限的上限，同官方
MAX_ITERATIONS_CEILING = 20

#: 送进 prompt 的答复正文上限，防止几万字的产出撑爆 grader 的上下文
EXCERPT_CHARS = 4000
#: 送进 prompt 的产物条数上限
ARTIFACT_LIMIT = 30

_TIMEOUT_S = llm_internal.INTERACTIVE_TIMEOUT_S
"""交互档：评估夹在用户等待路径中间，超时就当通过放行。"""

_MAX_TOKENS = 800
"""比原先的 400 宽一倍 —— 逐条打分要为每条 rubric 写一句理由。"""

_SYSTEM_PROMPT = (
    "你在核查一位 AI 员工的交付是否达成了用户的目标。你只能看到目标、验收标准和"
    "他交出来的东西，看不到他是怎么做的，也不能上网查证 —— 只按拿到的材料判断。\n"
    "只输出一个 JSON 对象，字段：\n"
    "- items: 数组，与给定的验收标准逐条对应且顺序一致，每项 "
    "{index: 整数, met: 布尔, reason: 一句话理由}。没有给验收标准时输出空数组；\n"
    "- applicable: 布尔，验收标准说的是不是这份交付的事。"
    "标准与交付物风马牛不相及（比如标准在说另一个任务）时置 false；\n"
    "- complete: 布尔，目标是否已经达成；\n"
    "- missing: 字符串，还差什么（complete 为 true 时留空）；\n"
    "- instruction: 字符串，要让这位员工补做什么，直接写成对他说的一句话"
    "（complete 为 true 时留空）。\n"
    "**逐条独立打分**：一条不满足不影响别条的判断，也不要因为整体印象好就把没做到"
    "的条目判成满足。\n"
    "判定从严不等于挑剔：目标已经达成、只是措辞还能更好的，一律判 complete=true；"
    "员工说明了做不到并给出了原因的，也判 complete=true —— 再问一遍不会有结果。"
    "只有确实漏做了用户明确要的东西，才判 complete=false。"
)

_CLOSING_PREFIX = (
    "这是最后一轮，不会再有追问。请不要再新开工作，只把已经做完的部分交代清楚："
    "已经完成了什么、产物在哪、还差什么没做到、以及后续要接着做的话该从哪继续。"
)


@dataclass(frozen=True)
class ArtifactRef:
    """产物的评估投影 —— grader 需要知道「交了什么」，不需要文件内容本身。"""

    name: str
    mime_type: str | None = None
    size: int | None = None

    def describe(self) -> str:
        parts = [self.name or "(未命名)"]
        if self.mime_type:
            parts.append(self.mime_type)
        if self.size is not None:
            parts.append(f"{self.size} 字节")
        return "，".join(parts)


@dataclass(frozen=True)
class Deliverable:
    """一轮交付：一段答复正文 + 本轮登记的产物。"""

    text: str = ""
    artifacts: tuple[ArtifactRef, ...] = ()

    @property
    def empty(self) -> bool:
        return not self.text.strip() and not self.artifacts


@dataclass(frozen=True)
class RubricVerdict:
    """一条验收标准的判定。"""

    text: str
    met: bool
    reason: str = ""


@dataclass(frozen=True)
class Grade:
    """一次评估的结论。"""

    result: OutcomeResult
    #: 下一轮要员工补做什么。只有 ``needs_revision`` 会非空
    instruction: str = ""
    items: tuple[RubricVerdict, ...] = ()
    #: grader 不可用而放行（结果是 ``satisfied``，但不是它真判出来的）
    degraded: bool = False

    @property
    def done(self) -> bool:
        """这一轮之后还要不要再派活。"""
        return self.result is not OutcomeResult.NEEDS_REVISION

    @property
    def needs_closing_round(self) -> bool:
        """要不要跑一次收尾确认轮。"""
        return self.result is OutcomeResult.MAX_ITERATIONS_REACHED


def clamp_max_iterations(value: int | None) -> int:
    """把迭代上限收敛到 ``[1, MAX_ITERATIONS_CEILING]``，空/非法值取默认。"""
    if not value or value < 1:
        return DEFAULT_MAX_ITERATIONS
    return min(int(value), MAX_ITERATIONS_CEILING)


def interrupted(items: tuple[RubricVerdict, ...] = ()) -> Grade:
    """评估活跃期间被中断。由调用方在取消时构造 —— grader 自己判不出这个。"""
    return Grade(result=OutcomeResult.INTERRUPTED, items=items)


def closing_instruction(grade: Grade) -> str:
    """``max_iterations_reached`` 那一次收尾确认轮要发的话。

    带上最后一次评估说的「还差什么」：收尾不是让员工再猜一遍，是让他对着已知的
    缺口把话说清楚。
    """
    missing = ", ".join(v.text for v in grade.items if not v.met)
    if grade.instruction:
        return f"{_CLOSING_PREFIX}\n上一轮核查还提到：{grade.instruction}"
    if missing:
        return f"{_CLOSING_PREFIX}\n上一轮核查认为还没满足的验收标准：{missing}"
    return _CLOSING_PREFIX


async def grade(
    db: AsyncSession,
    *,
    objective: str,
    deliverable: Deliverable,
    rubric: list[str] | tuple[str, ...] = (),
    iteration: int = 1,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
    purpose: str = "outcome_grade",
) -> Grade:
    """评一轮交付。

    ``iteration`` 从 1 起，是「这是第几次评估」。判定要补做、但轮次已经用尽时返回
    :attr:`OutcomeResult.MAX_ITERATIONS_REACHED` 而不是 ``needs_revision`` ——
    调用方据此跑一次收尾确认轮，那一轮不再进来。

    ``rubric`` 为空是允许的：退化成按 ``objective`` 整体判定，也就是接上 grader
    之前的行为。有 rubric 时逐条打分。
    """
    limit = clamp_max_iterations(max_iterations)

    if deliverable.empty:
        # 什么都没交，没得评。这不是「达成」，但也轮不到 grader 说话 —— 上游的
        # 失败/超时语义已经把这种情况讲清楚了。
        return Grade(result=OutcomeResult.SATISFIED, degraded=True)

    criteria = tuple(str(x).strip() for x in rubric if str(x).strip())
    parsed = await llm_internal.chat_json(
        db, _SYSTEM_PROMPT, _build_user_content(objective, deliverable, criteria),
        temperature=0.1, max_tokens=_MAX_TOKENS, timeout=_TIMEOUT_S, purpose=purpose,
    )
    if parsed is None:
        logger.info("outcome_grader[%s]: grader unavailable, passing through", purpose)
        return Grade(result=OutcomeResult.SATISFIED, degraded=True)

    items = _parse_items(parsed, criteria)

    if parsed.get("applicable") is False:
        # rubric 与交付物不匹配。让员工再做一轮也没用 —— 要改的是验收标准。
        return Grade(result=OutcomeResult.FAILED, items=items)

    if parsed.get("complete") is not False:
        return Grade(result=OutcomeResult.SATISFIED, items=items)

    instruction = _instruction_of(parsed, items)
    if not instruction:
        # 判了不达成却说不出要补什么，等于没结论，按放行处理。
        return Grade(result=OutcomeResult.SATISFIED, items=items, degraded=True)

    if iteration >= limit:
        return Grade(
            result=OutcomeResult.MAX_ITERATIONS_REACHED,
            instruction=instruction, items=items,
        )
    return Grade(
        result=OutcomeResult.NEEDS_REVISION, instruction=instruction, items=items,
    )


def _build_user_content(
    objective: str, deliverable: Deliverable, rubric: tuple[str, ...],
) -> str:
    lines = [f"用户的目标：\n{objective.strip()}", ""]
    if rubric:
        listed = "\n".join(f"{i}. {text}" for i, text in enumerate(rubric))
        lines += [f"验收标准（逐条打分，index 即下面的序号）：\n{listed}", ""]
    else:
        lines += ["验收标准：（无，按目标整体判断）", ""]
    lines += [f"他的答复：\n{deliverable.text.strip()[:EXCERPT_CHARS]}", ""]
    shown = deliverable.artifacts[:ARTIFACT_LIMIT]
    if shown:
        listed = "\n".join(f"- {a.describe()}" for a in shown)
        more = len(deliverable.artifacts) - len(shown)
        if more > 0:
            listed += f"\n- （另有 {more} 个未列出）"
        lines.append(f"他这一轮生成的文件：\n{listed}")
    else:
        lines.append("他这一轮生成的文件：（无）")
    return "\n".join(lines)


def _parse_items(
    parsed: dict, rubric: tuple[str, ...],
) -> tuple[RubricVerdict, ...]:
    """把逐条打分结果对回 rubric 原文。

    以 rubric 为准而不是以模型返回的数组为准：漏返、多返、乱序都只影响某一条的
    判定，不该让整个结论作废。没对上的条目按「未满足」处理 —— 说不清楚就是没做到。
    """
    if not rubric:
        return ()
    by_index: dict[int, dict] = {}
    raw = parsed.get("items")
    if isinstance(raw, list):
        for pos, entry in enumerate(raw):
            if not isinstance(entry, dict):
                continue
            try:
                idx = int(entry.get("index", pos))
            except (TypeError, ValueError):
                idx = pos
            by_index.setdefault(idx, entry)
    verdicts = []
    for i, text in enumerate(rubric):
        entry = by_index.get(i) or {}
        verdicts.append(RubricVerdict(
            text=text,
            met=entry.get("met") is True,
            reason=str(entry.get("reason") or "").strip(),
        ))
    return tuple(verdicts)


def _instruction_of(parsed: dict, items: tuple[RubricVerdict, ...]) -> str:
    instruction = str(parsed.get("instruction") or "").strip()
    if instruction:
        return instruction
    missing = str(parsed.get("missing") or "").strip()
    if not missing:
        # 模型没写 missing 时，用逐条打分里没满足的那些顶上 —— 这正是有 rubric
        # 的好处：不达成的理由本来就是具体的。
        missing = ", ".join(v.text for v in items if not v.met)
    return f"还差这些，请补上：{missing}" if missing else ""
