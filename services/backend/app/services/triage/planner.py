"""分诊决策 — 定「通用助手自己干」还是「交给员工干」（一个人还是一队人）。

LLM 只负责判断，不负责执行，且它给的 id 一律不可信（模型会编造 instance id），
必须对候选集做白名单过滤。任何环节失败（组织没配 LLM Proxy、无法连接 Proxy、
返回不是 JSON、给的 id 全是编的）都自动降级，不再让用户手动选择：dispatch 链路
降到 ``self``（通用助手接住），triage portal 链路降到相关度最高的候选
（``single``）。仅在完全没有候选、且没有通用助手可用时才降级为 ``ask``。
分诊是提效功能，不允许因它挡住用户发消息。

``self`` 这一档只对 **dispatch 链路**开放（``allow_self=True``）—— 见
``_system_prompt`` 的说明。

平台还有一个**自动建群开关**（``auto_group``，见
``services/dispatch/settings.py``），默认关。关着时 ``single``/``group`` 不再是
平台可以自行选择的路：只有用户**自己开口**要求转手或组队才走得通，其余一律
``self``。这一条不靠 prompt 自觉 —— ``decide`` 拿模型回填的 ``explicit_handoff``
做复核，判不出用户点过名就把决策改回 ``self``。
"""

from __future__ import annotations

import logging

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.triage import (
    GROUP_MEMBER_MAX,
    GROUP_MEMBER_MIN,
    QUESTION_MAX,
    LlmDecision,
    TriagePlan,
)
from app.services import llm_internal
from app.services.triage.matcher import Candidate, group_by_cluster

logger = logging.getLogger(__name__)

# 置信度阈值：single 高于此值直接执行，group 高于此值给出组队建议（仍需用户确认）
SINGLE_AUTO_THRESHOLD = 0.75
GROUP_SUGGEST_THRESHOLD = 0.70

# 送进 prompt 的候选自述截断长度
_SUMMARY_IN_PROMPT = 300
# LLM 决策超时：分诊在用户等待路径上，所以比其他内部推理短一档。**别再写死** ——
# 值取决于部署里那个系统默认模型有多快，带思考的开源模型一次决策就要 30s+。
_LLM_TIMEOUT_S = llm_internal.INTERACTIVE_TIMEOUT_S

def _system_prompt(
    allow_self: bool, allow_clarify: bool = False, auto_group: bool = True,
) -> str:
    """分派员的系统提示。前两个开关各决定枚举里有没有对应的那一档。

    只有 dispatch 链路开放 ``self``：那边站着一个真实的通用助手实例，有沙箱、有
    工具、能写文件，「自己做」是一个真能落地的动作。triage portal 那条链路的落点
    只有「绑定单聊」和「建办公室」，给它 ``self`` 只会换来一个上层处理不了的
    决策。``clarify`` 同理 —— 反问要有人开口，那个人就是通用助手。

    开放 ``self`` 时还要给它一个**偏置**：拿不准就选 self。派给不够贴合的员工要
    多等一轮、多丢一层上下文，而通用助手自己答的边际成本只有一次模型调用 ——
    两种错法的代价不对称，默认值就该偏向便宜的那一边。

    这个偏置有一个例外，且它必须写在偏置**之前**：**用户自己点名要转手时不适用**。
    偏置的全部理由是替用户省下那一轮等待，用户开口说「找几个智能体来做」，就是
    已经决定要付这个代价 —— 再替他省，省掉的是他的指令。少了这条例外，「协调
    合适的智能体组队完成」会和「帮我查个资料」走同一套判据，照样收敛到 self。

    *allow_clarify* 关掉时（澄清轮次到顶）额外要求模型**声明假设**：此时它已经
    没有再问一次的余地，把「我按 X 理解来做」说出口，用户才知道该不该打断。

    *auto_group* 关掉时（平台默认）规则整个换一套：「谁更专业」不再是选 single /
    group 的理由，**只有用户自己开口要转手**才是。此时那条 self 偏置也就没用了 ——
    它是在两条都开放的路之间做取舍，而这里只剩一条。改为要求模型回填
    ``explicit_handoff``，把「用户到底有没有点名」摆成一个可复核的字段（``decide``
    会据它复核，见模块 docstring）。
    """
    picks = ["self"] if allow_self else []
    if allow_clarify:
        picks.append("clarify")
    enum = "|".join([*picks, "single", "group", "ask"])
    rules: list[str] = []
    if allow_self:
        # 这条要排在 self 那两条之前：用户已经把「谁来做」定了，后面那个「拿不准
        # 就选 self」的偏置便无从适用 —— 那个偏置是替用户省一轮等待，用户自己
        # 说要多等这一轮，就没有什么可省的了。
        rules.append(
            "- **用户明确要求交给别人做时，不许用 self**。「找几个智能体」「组个群」"
            "「协调团队」「让专业的来」这类话是已经下达的指示，不是可供权衡的一种"
            "选项：点名要多方协作的按 group，只说要转给专业的按 single。候选里没有"
            "完全对口的就挑最接近的，而不是退回 self 自己做 —— 用户要的是转手这个"
            "动作本身；\n"
        )
        if auto_group:
            rules.append(
                "- 通用助手本人也有沙箱和工具：能联网检索、执行脚本算数、读写文件、"
                "生成文档与表格。用户**没有**指定由谁来做、且问题落在这类通用能力里"
                "（搜索、查资料、计算、总结、读文档、拆需求、讨论方案、平台使用问题），"
                "或者候选里没有一位的能力对这件事有实打实的优势时，用 self，agents 留空；\n"
            )
        else:
            # 自动建群关掉：上面那条（用户点名）成了通往 single/group 的唯一入口，
            # 这一条就要把「其余全归 self」说死。别再提「谁更专业」—— 那是开着
            # 自动建群时才成立的权衡理由，留在这儿只会给模型一个绕过去的口子。
            rules.append(
                "- 除上面那一条之外，**其余情况一律用 self**，agents 留空。通用助手"
                "本人有沙箱和工具：能联网检索、执行脚本算数、读写文件、生成文档与"
                "表格，专业问题也先由它按自己的能力做到能做的程度。「清单里有人更"
                "专业」**不是**转手的理由 —— 这个平台已经关掉了自动组队，只有用户"
                "自己开口要转手时才转；\n"
            )
            rules.append(
                "- explicit_handoff 填 true 当且仅当**用户这句话里自己要求了转手或"
                "组队**（「找几个智能体」「叫上某某」「组个群」「让专业的来」「安排"
                "团队」这类）。只是描述了一件专业的活（「做个竞品分析」「写个爬虫」）"
                "**不算**要求转手，填 false 并用 self；拿不准时填 false；\n"
            )
    if allow_clarify:
        rules.append(
            "- 缺一条**关键信息**、以至于不同的理解会导致完全不同的做法时，用 "
            "clarify，agents 留空，question 写你要问的那**一句**话；\n"
            "- clarify 的门槛要高：能先做出个初稿再让用户纠偏的，一律不要问 —— "
            "「写份周报」不用问格式，先写一版就是了；「把这批数据导进系统」才值得"
            "问是哪个系统。范围大、要求笼统都不算缺信息，那只说明该你来提方案；\n"
            "- question 要给出具体的选项或方向（「你是要 A 还是 B」），不要问"
            "「请提供更多信息」这种把球踢回去的话，也不要一次问好几件事；\n"
        )
    rules.append("- 一个员工的能力足以覆盖整个问题时用 single，agents 只填这一个；\n")
    rules.append(
        f"- 问题跨多个领域、需要不同能力配合时用 group，agents 填 {GROUP_MEMBER_MIN}"
        f"-{GROUP_MEMBER_MAX} 个，并指定其中一个当 coordinator（负责拆解与汇总）；\n"
    )
    if allow_self:
        if auto_group:
            rules.append(
                "- 用户没指定由谁来做、且在 self 与 single 之间拿不准时选 self："
                "转手一次要多等一轮、多丢一层"
                "上下文，只有「有人明显更专业」才值得付这个代价。职位名字像不像不算"
                "优势，要看对得上的具体能力 —— 「做个销售数据的同比分析」是通用活，"
                "「接进对方的 BI 系统取数」才是数据分析师的活；\n"
            )
        # auto_group 关掉时这条偏置没有对象：single 只剩「用户点名」这一个入口，
        # 不再是一条可以与 self 权衡的路，再写一遍「拿不准选 self」纯属噪声。
        rules.append("- ask 只在完全无法判断时用，agents 留空；\n")
    else:
        rules.append("- 没有员工的能力对得上，或信息不足以判断时用 ask，agents 留空；\n")
    rules.append("- agents 与 coordinator 只能填清单里出现过的员工编号，不得编造；\n")
    rules.append("- confidence 是你对该判断的置信度，0 到 1；\n")
    rules.append(
        "- reason 用一句中文说明这么定的理由：交给员工时引用他们的具体能力，"
        "自己做时说明为什么不需要转手；\n"
    )
    if allow_self and not allow_clarify:
        # 澄清轮次已经用完（或本轮压根不给这一档）。这时候「信息不足」不再是一个
        # 可选的出口，只能带着现有信息干 —— 那就把理解摆到台面上，让用户能纠。
        rules.append(
            "- 这次不能再反问用户了。信息仍然不全时按最合理的一种理解直接做，"
            "并在 reason 里明写「我按……来理解」，把你补上的那个假设说出来；\n"
        )
    # single 也要填：dispatch 链路里「交给员工」一律建群（已决策 §7-2），单人群
    # 同样要有名字。triage portal 那条链路 single 是绑单聊、用不上，多填一个字段
    # 的代价远小于两条链路各给一份 prompt。
    rules.append(
        "- group_name 在 single 与 group 时都要填，8 个汉字以内，概括这件事要解决"
        "什么（会用作协作群聊的名字）；\n"
    )
    rules.append("- 不要 emoji，不要输出 JSON 以外的任何内容。")

    return (
        "你是一个任务分派员。用户给出一个待解决的问题，以及一批可用 AI 员工的能力"
        "清单。请判断该由谁来做，输出严格 JSON：\n"
        f'{{"decision": "{enum}", "agents": ["员工编号"], '
        '"coordinator": "员工编号", "confidence": 0.0, "reason": "中文理由", '
        '"group_name": "组队时的办公室名称"'
        + (', "question": "要反问用户的一句话"' if allow_clarify else "")
        + (', "explicit_handoff": false' if allow_self and not auto_group else "")
        + "}\n"
        "规则：\n" + "".join(rules)
    )


def _render_candidates(candidates: list[Candidate]) -> str:
    """把候选渲染成编号清单。

    用序号而非 instance id 做编号：uuid 会浪费 token，且模型更容易在长串上出错。
    """
    lines = []
    for idx, c in enumerate(candidates, start=1):
        parts = [f"[{idx}] {c.name}"]
        if c.description:
            parts.append(f"定位：{c.description}")
        if c.summary:
            parts.append(f"能力：{c.summary[:_SUMMARY_IN_PROMPT]}")
        if c.keywords:
            parts.append("关键词：" + "、".join(c.keywords[:12]))
        if not c.online:
            parts.append("（当前离线）")
        lines.append(" ｜ ".join(parts))
    return "\n".join(lines)


def _resolve_refs(refs: list[str], candidates: list[Candidate]) -> list[str]:
    """把 LLM 给的编号/名称/id 映射回 instance_id，非法项直接丢弃。"""
    by_index = {str(i): c.instance_id for i, c in enumerate(candidates, start=1)}
    by_id = {c.instance_id: c.instance_id for c in candidates}
    by_name = {c.name.strip().lower(): c.instance_id for c in candidates}

    out: list[str] = []
    for ref in refs:
        token = str(ref).strip().strip("[]")
        resolved = (
            by_index.get(token)
            or by_id.get(token)
            or by_name.get(token.lower())
        )
        if resolved and resolved not in out:
            out.append(resolved)
    return out


def _fallback_plan(
    reason: str,
    candidates: list[Candidate] | None = None,
    *,
    allow_self: bool = False,
) -> TriagePlan:
    """降级处理：有通用助手就交给它，否则自动选最相关的候选，都没有才交回上层。

    *allow_self* 时优先 ``self``：判断能力已经没了（LLM 不可用），这时候按关键词
    序把活派给一位可能只沾了个边的员工，比让通用助手自己接住更冒险 —— 它至少
    有沙箱有工具，答不了也会说答不了，而错派出去的代价是用户多等一轮再拿到一份
    不对路的东西。

    没有通用助手时沿用原口径：候选列表已由 matcher 按相关度排序（在线优先、分数
    降序），直接取首位。即使 LLM 不可用，关键词/向量匹配仍能给出可用顺序。
    """
    if allow_self:
        return TriagePlan(
            decision="self",
            chosen_ids=[],
            confidence=0.0,
            reason=f"{reason}，我先自己来处理",
            llm_used=False,
            needs_confirm=False,
        )
    if candidates:
        top = candidates[0]
        return TriagePlan(
            decision="single",
            chosen_ids=[top.instance_id],
            confidence=0.0,
            reason=f"{reason}，已自动选择最相关的「{top.name}」",
            llm_used=False,
            needs_confirm=False,
        )
    return TriagePlan(
        decision="ask",
        chosen_ids=[],
        confidence=0.0,
        reason=reason,
        llm_used=False,
        needs_confirm=True,
    )


def _handoff_requested(
    raw: LlmDecision, *, allow_self: bool, auto_group: bool,
) -> bool:
    """关掉自动建群时，这次 ``single``/``group`` 是不是**用户自己要的**。

    ``auto_group`` 开着时恒真 —— 那时平台本来就可以自行决定要不要组队，没有什么
    可复核的。

    ``allow_self`` 关着时也恒真：``self`` 这一档压根不在枚举里（通用助手没就绪，
    或这是 triage portal 那条链路），把 single 改成 self 只会得到一个上层没有落点
    的决策。开关管的是「平台要不要**替用户**决定组队」，不是「平台有没有别的路可走」。

    其余情况就看模型回填的 ``explicit_handoff``。它是个自述字段，模型可以填错，
    但填错的方向是有偏的：prompt 已经把「只描述了一件专业的活不算要求转手」和
    「拿不准填 false」写死，错法基本落在「该转的没转」那一侧 —— 而那一侧的代价
    只是通用助手先自己答一轮，用户再说一句就能转手。
    """
    if auto_group or not allow_self:
        return True
    return raw.explicit_handoff


def _same_cluster_subset(ids: list[str], candidates: list[Candidate]) -> list[str]:
    """把成员裁到同一个集群内 —— 跨集群成员无法入同一个办公室。

    保留 ``ids`` 里成员数最多的那个集群；同数量时保留靠前的（LLM 把最相关的排前）。
    """
    chosen = [c for c in candidates if c.instance_id in ids]
    if not chosen:
        return []
    groups = group_by_cluster(chosen)
    if len(groups) == 1:
        return [c.instance_id for c in chosen]

    best = max(groups.values(), key=lambda g: (len(g), -ids.index(g[0].instance_id)))
    kept = {c.instance_id for c in best}
    dropped = [c.name for c in chosen if c.instance_id not in kept]
    logger.info("triage.planner: dropped cross-cluster members: %s", dropped)
    return [c.instance_id for c in chosen if c.instance_id in kept]


async def decide(
    db: AsyncSession,
    objective: str,
    candidates: list[Candidate],
    *,
    allow_self: bool = False,
    allow_clarify: bool = False,
    auto_group: bool = True,
) -> TriagePlan:
    """判断由谁来解决这个问题。永不抛异常。

    *allow_self* 表示调用方手上有一个就绪的通用助手实例可以接活（dispatch 链路，
    见 ``_system_prompt``）。开着它时「没人比通用助手更合适」是一个正常结论，而
    不是一次失败 —— 候选为空、LLM 不可用、模型没给出有效人选，全都收敛到
    ``self`` 而不是把选择义务退还给用户。

    *allow_clarify* 表示这一轮还允许反问（澄清轮次没到顶）。它**从不**在降级路径
    上出现：LLM 都不可用了，反问只会换来第二轮同样的不可用，而用户白等一轮。

    *auto_group* 表示平台允许**自动**拉人建群（系统级开关，默认关，见
    ``services/dispatch/settings.py``）。关着时 ``single``/``group`` 只留「用户
    自己开口要转手」这一个入口：prompt 先按这套规则写（``_system_prompt``），
    模型给完还要过一道 ``_handoff_requested`` 的复核 —— prompt 约束不住的那部分
    在这里兜住，判不出用户点过名就改回 ``self``。
    """
    if not candidates:
        return _fallback_plan(
            "当前没有可用的 AI 员工，请先创建或申请权限",
            allow_self=allow_self,
        )

    parsed, failure = await llm_internal.chat_json_ex(
        db, _system_prompt(allow_self, allow_clarify, auto_group),
        f"待解决的问题：\n{objective}\n\n可用 AI 员工：\n{_render_candidates(candidates)}",
        temperature=0.2, max_tokens=768, timeout=_LLM_TIMEOUT_S,
        purpose="triage_planner",
    )
    if not parsed:
        # 带上归因：各种失败原因（没配置 / 连不上 / 超时 / 被拒 / 响应异常 /
        # 不是 JSON）要采取的动作完全不同，只说一句「不可用」等于让用户去翻 pod 日志。
        detail = llm_internal.describe_failure(failure)
        return _fallback_plan(
            f"智能分派不可用（{detail}）" if detail else "智能分派不可用",
            candidates, allow_self=allow_self,
        )

    try:
        raw = LlmDecision.model_validate(parsed)
    except ValidationError as exc:
        logger.warning("triage.planner: invalid decision shape: %s", exc)
        return _fallback_plan("智能分派返回格式异常", candidates, allow_self=allow_self)

    chosen = _resolve_refs(raw.agents, candidates)
    coordinator = None
    if raw.coordinator:
        resolved = _resolve_refs([raw.coordinator], candidates)
        coordinator = resolved[0] if resolved else None

    if raw.decision in ("single", "group") and not _handoff_requested(
        raw, allow_self=allow_self, auto_group=auto_group,
    ):
        # 平台关掉了自动建群，而这一轮用户并没有开口要转手：模型挑没挑出人都不
        # 作数，通用助手自己接住。reason 保留模型对这件事性质的判断，后面补一句
        # 交代为什么没转手 —— 用户看到的是「这轮我自己做」的依据，顺带知道平台
        # 上有这么个开关，想转手要么自己说一句、要么让管理员打开它。
        logger.info(
            "triage.planner: auto_group off and no explicit handoff, "
            "overriding %s -> self", raw.decision,
        )
        base = raw.reason.strip()
        return TriagePlan(
            decision="self",
            chosen_ids=[],
            confidence=raw.confidence,
            reason=(f"{base}。" if base else "") + "平台未开启自动组建群聊，这一轮我自己来做",
            llm_used=True,
            needs_confirm=False,
        )

    if raw.decision == "self":
        # 没开 self 的链路收到 self（模型自作主张）：当成「没给出人选」按降级走，
        # 而不是把一个上层没有落点的决策原样透出去。
        if not allow_self:
            return _fallback_plan("智能分派未给出有效人选", candidates)
        return TriagePlan(
            decision="self",
            chosen_ids=[],
            confidence=raw.confidence,
            reason=raw.reason,
            llm_used=True,
            needs_confirm=False,
        )

    if raw.decision == "clarify":
        question = raw.question.strip()[:QUESTION_MAX]
        # 没开这一档却收到 clarify，或者开了但没问出问题：都当「这一轮判断不出来」
        # 按降级走。停下来说一句「我需要更多信息」而不给出问题，比不问更差。
        if not allow_clarify or not question:
            if not allow_clarify:
                logger.info("triage.planner: clarify not allowed this round, degrading")
            return _fallback_plan(
                "智能分派未给出有效人选", candidates, allow_self=allow_self,
            )
        return TriagePlan(
            decision="clarify",
            chosen_ids=[],
            confidence=raw.confidence,
            reason=raw.reason,
            question=question,
            llm_used=True,
            needs_confirm=False,
        )

    if raw.decision == "single":
        if not chosen:
            return _fallback_plan(
                "智能分派未给出有效人选", candidates, allow_self=allow_self,
            )
        return TriagePlan(
            decision="single",
            chosen_ids=chosen[:1],
            confidence=raw.confidence,
            reason=raw.reason,
            group_name=raw.group_name.strip(),
            llm_used=True,
            needs_confirm=raw.confidence < SINGLE_AUTO_THRESHOLD,
        )

    if raw.decision == "group":
        chosen = _same_cluster_subset(chosen, candidates)[:GROUP_MEMBER_MAX]
        if len(chosen) < GROUP_MEMBER_MIN:
            # 组队意图但只剩一个有效成员：退化为单聊而不是空跑一次组队
            if chosen:
                return TriagePlan(
                    decision="single",
                    chosen_ids=chosen,
                    confidence=raw.confidence,
                    reason=raw.reason,
                    group_name=raw.group_name.strip(),
                    llm_used=True,
                    needs_confirm=True,
                )
            return _fallback_plan(
                "智能分派未给出有效人选", candidates, allow_self=allow_self,
            )
        if raw.confidence < GROUP_SUGGEST_THRESHOLD:
            return TriagePlan(
                decision="ask",
                chosen_ids=chosen,
                confidence=raw.confidence,
                reason=raw.reason,
                llm_used=True,
                needs_confirm=True,
            )
        if coordinator not in chosen:
            # 未指定或指定了被裁掉的成员：由第一名（LLM 排序最相关）兜底当 TL
            coordinator = chosen[0]
        return TriagePlan(
            decision="group",
            chosen_ids=chosen,
            coordinator_id=coordinator,
            confidence=raw.confidence,
            reason=raw.reason,
            group_name=raw.group_name.strip(),
            llm_used=True,
            # 建群是有副作用的操作（新建办公室、部署插件），一律先问用户
            needs_confirm=True,
        )

    return TriagePlan(
        decision="ask",
        chosen_ids=chosen,
        confidence=raw.confidence,
        reason=raw.reason or "问题描述还不足以判断由谁来做，请补充或手动选择",
        llm_used=True,
        needs_confirm=True,
    )
