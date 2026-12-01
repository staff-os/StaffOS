"""分诊决策：白名单过滤、阈值分支、全链路降级。"""

import pytest

from app.services.triage import planner
from app.services.triage.matcher import Candidate


def _c(instance_id: str, name: str, cluster: str = "c1") -> Candidate:
    return Candidate(
        instance_id=instance_id,
        name=name,
        description="",
        summary="",
        keywords=[],
        cluster_id=cluster,
        online=True,
        score=0.8,
    )


@pytest.fixture
def candidates():
    return [
        _c("i1", "数据分析师"),
        _c("i2", "文案助手"),
        _c("i3", "运维专家", cluster="c2"),
    ]


def _stub_llm(monkeypatch, payload):
    """接管 ``decide`` 真正调用的那个入口。

    它调的是 ``chat_json_ex``（要拿失败归因），不是 ``chat_json`` —— 打错桩子的
    后果不是报错而是**静默走降级**，整组用例看着绿，实际上一条 LLM 分支都没验到。
    """
    async def _chat_json_ex(*args, **kwargs):
        return payload, None

    monkeypatch.setattr(planner.llm_internal, "chat_json_ex", _chat_json_ex)


# ── 引用解析 ────────────────────────────────────────

def test_resolve_refs_accepts_index_id_and_name(candidates):
    got = planner._resolve_refs(["1", "[2]", "i3"], candidates)
    assert got == ["i1", "i2", "i3"]


def test_resolve_refs_drops_fabricated_ids(candidates):
    got = planner._resolve_refs(["i-does-not-exist", "99", ""], candidates)
    assert got == []


def test_resolve_refs_dedups(candidates):
    assert planner._resolve_refs(["1", "i1", "数据分析师"], candidates) == ["i1"]


def test_same_cluster_subset_keeps_largest_cluster(candidates):
    assert planner._same_cluster_subset(["i1", "i2", "i3"], candidates) == ["i1", "i2"]


def test_same_cluster_subset_single_cluster_untouched(candidates):
    assert planner._same_cluster_subset(["i3"], candidates) == ["i3"]
    assert planner._same_cluster_subset([], candidates) == []


# ── 决策分支 ────────────────────────────────────────

async def test_no_candidates_degrades_to_ask():
    plan = await planner.decide(None, "随便做点什么", [])
    assert plan.decision == "ask"
    assert plan.llm_used is False
    assert plan.needs_confirm is True


async def test_llm_unavailable_auto_picks_top_candidate(monkeypatch, candidates):
    _stub_llm(monkeypatch, None)
    plan = await planner.decide(None, "做个报表", candidates)
    assert plan.decision == "single"
    assert plan.llm_used is False
    assert plan.chosen_ids == ["i1"]  # candidates[0]，已按分数排序
    assert plan.needs_confirm is False


async def test_malformed_llm_payload_auto_picks_top_candidate(monkeypatch, candidates):
    _stub_llm(monkeypatch, {"decision": "不认识的取值"})
    plan = await planner.decide(None, "做个报表", candidates)
    assert plan.decision == "single"
    assert plan.llm_used is False
    assert plan.chosen_ids == ["i1"]


async def test_high_confidence_single_executes_without_confirm(monkeypatch, candidates):
    _stub_llm(monkeypatch, {
        "decision": "single", "agents": ["1"], "confidence": 0.9, "reason": "会做报表",
    })
    plan = await planner.decide(None, "做个报表", candidates)
    assert plan.decision == "single"
    assert plan.chosen_ids == ["i1"]
    assert plan.needs_confirm is False
    assert plan.llm_used is True


async def test_low_confidence_single_needs_confirm(monkeypatch, candidates):
    _stub_llm(monkeypatch, {
        "decision": "single", "agents": ["1"], "confidence": 0.5, "reason": "不太确定",
    })
    plan = await planner.decide(None, "做个报表", candidates)
    assert plan.decision == "single"
    assert plan.needs_confirm is True


async def test_single_with_only_fabricated_ids_auto_picks_top(monkeypatch, candidates):
    _stub_llm(monkeypatch, {
        "decision": "single", "agents": ["编造的"], "confidence": 0.99,
    })
    plan = await planner.decide(None, "做个报表", candidates)
    assert plan.decision == "single"
    assert plan.llm_used is False
    assert plan.chosen_ids == ["i1"]


async def test_group_trims_cross_cluster_and_sets_coordinator(monkeypatch, candidates):
    _stub_llm(monkeypatch, {
        "decision": "group", "agents": ["1", "2", "3"], "coordinator": "2",
        "confidence": 0.85, "reason": "报表加邮件", "group_name": "季度汇报",
    })
    plan = await planner.decide(None, "做报表并起草邮件", candidates)

    assert plan.decision == "group"
    # i3 属于另一个集群，被裁掉
    assert plan.chosen_ids == ["i1", "i2"]
    assert plan.coordinator_id == "i2"
    assert plan.group_name == "季度汇报"
    # 建群有副作用，永远要用户确认
    assert plan.needs_confirm is True


async def test_group_falls_back_to_first_member_as_coordinator(monkeypatch, candidates):
    _stub_llm(monkeypatch, {
        "decision": "group", "agents": ["1", "2"], "coordinator": "3",
        "confidence": 0.8,
    })
    plan = await planner.decide(None, "做报表并起草邮件", candidates)
    # coordinator 指向被裁掉的成员，回落到首位
    assert plan.coordinator_id == "i1"


async def test_group_member_count_capped(monkeypatch):
    many = [_c(f"i{n}", f"员工{n}") for n in range(1, 9)]
    _stub_llm(monkeypatch, {
        "decision": "group",
        "agents": [str(n) for n in range(1, 9)],
        "confidence": 0.9,
    })
    plan = await planner.decide(None, "干很多事", many)
    assert len(plan.chosen_ids) == planner.GROUP_MEMBER_MAX


async def test_low_confidence_group_becomes_ask_with_suggestion(monkeypatch, candidates):
    _stub_llm(monkeypatch, {
        "decision": "group", "agents": ["1", "2"], "confidence": 0.4,
    })
    plan = await planner.decide(None, "做报表并起草邮件", candidates)
    assert plan.decision == "ask"
    # 建议名单仍然带回去，前端可以预选
    assert plan.chosen_ids == ["i1", "i2"]
    assert plan.llm_used is True


async def test_group_with_one_valid_member_degrades_to_single(monkeypatch, candidates):
    _stub_llm(monkeypatch, {
        "decision": "group", "agents": ["1", "编造的"], "confidence": 0.9,
    })
    plan = await planner.decide(None, "做报表", candidates)
    assert plan.decision == "single"
    assert plan.chosen_ids == ["i1"]
    assert plan.needs_confirm is True


async def test_ask_keeps_llm_reason(monkeypatch, candidates):
    _stub_llm(monkeypatch, {
        "decision": "ask", "agents": [], "confidence": 0.2, "reason": "问题太笼统",
    })
    plan = await planner.decide(None, "帮我搞一下", candidates)
    assert plan.decision == "ask"
    assert plan.reason == "问题太笼统"
    assert plan.llm_used is True


# ── 通用助手自己做（allow_self） ──────────────────────
#
# 只有 dispatch 链路开这一档：那边站着一个真实的通用助手实例。triage portal 的
# 落点只有「绑定单聊」和「建办公室」，拿到 self 会卡在一个没有落点的决策上。

def test_prompt_only_offers_self_when_the_assistant_is_there():
    off, on = planner._system_prompt(False), planner._system_prompt(True)
    assert '"single|group|ask"' in off
    assert "用 self" not in off
    assert '"self|single|group|ask"' in on
    # 偏置：拿不准就自己做。派给不够贴合的员工比自己答更糟。
    assert "拿不准时选 self" in on


async def test_self_decision_carries_no_members(monkeypatch, candidates):
    _stub_llm(monkeypatch, {
        "decision": "self", "agents": [], "confidence": 0.8, "reason": "查一下就行",
    })
    plan = await planner.decide(None, "帮我查个资料", candidates, allow_self=True)

    assert plan.decision == "self"
    assert plan.chosen_ids == []
    assert plan.needs_confirm is False
    assert plan.llm_used is True


async def test_self_is_rejected_when_not_offered(monkeypatch, candidates):
    """模型自作主张给了 self：按「没给出人选」降级，不透出上层没有落点的决策。"""
    _stub_llm(monkeypatch, {"decision": "self", "agents": [], "confidence": 0.9})
    plan = await planner.decide(None, "帮我查个资料", candidates)

    assert plan.decision == "single"
    assert plan.chosen_ids == ["i1"]


async def test_llm_unavailable_hands_over_to_the_assistant(monkeypatch, candidates):
    """判断能力没了的时候，按关键词序把活派出去比自己接住更冒险。"""
    _stub_llm(monkeypatch, None)
    plan = await planner.decide(None, "做个报表", candidates, allow_self=True)

    assert plan.decision == "self"
    assert plan.chosen_ids == []
    assert plan.llm_used is False


async def test_no_candidates_with_assistant_is_not_a_dead_end(candidates):
    """一个候选都没召回不再是「交回用户」—— 没人比通用助手更合适正是 self。"""
    plan = await planner.decide(None, "做个报表", [], allow_self=True)
    assert plan.decision == "self"


# ── 自动建群开关（auto_group） ─────────────────────────
#
# 平台级开关，默认关（app/services/dispatch/settings.py）。关着时 single/group
# 只剩「用户自己开口要转手」这一个入口，其余一律 self。


def test_prompt_drops_the_who_is_more_professional_reasoning_when_auto_group_is_off():
    """关掉自动建群后，「有人更专业」不该再作为转手的理由留在 prompt 里。"""
    on = planner._system_prompt(True, auto_group=True)
    off = planner._system_prompt(True, auto_group=False)

    assert "拿不准时选 self" in on
    assert "拿不准时选 self" not in off
    # 用户点名要转手仍然是一等入口，两套 prompt 都保留
    assert "不许用 self" in on
    assert "不许用 self" in off
    # 关着时要模型回填这一项，planner 据它复核
    assert "explicit_handoff" not in on
    assert "explicit_handoff" in off
    assert "其余情况一律用 self" in off


def test_prompt_keeps_explicit_handoff_out_when_self_is_not_on_the_table():
    """self 不在枚举里时不要这个字段：那条链路没有可退的落点，问了也没用。"""
    off = planner._system_prompt(False, auto_group=False)
    assert "explicit_handoff" not in off


async def test_auto_group_off_overrides_single_into_self(monkeypatch, candidates):
    """没有用户点名，模型挑没挑出人都不作数 —— 通用助手自己接住。"""
    _stub_llm(monkeypatch, {
        "decision": "single", "agents": ["1"], "confidence": 0.9,
        "reason": "这是数据分析的活", "explicit_handoff": False,
    })
    plan = await planner.decide(
        None, "做个销售数据同比", candidates, allow_self=True, auto_group=False,
    )

    assert plan.decision == "self"
    assert plan.chosen_ids == []
    assert plan.needs_confirm is False
    # 模型对这件事性质的判断留着，后面补一句交代为什么没转手
    assert "这是数据分析的活" in plan.reason
    assert "平台未开启自动组建群聊" in plan.reason


async def test_auto_group_off_overrides_group_into_self(monkeypatch, candidates):
    _stub_llm(monkeypatch, {
        "decision": "group", "agents": ["1", "2"], "coordinator": "1",
        "confidence": 0.95, "reason": "跨两个领域", "explicit_handoff": False,
    })
    plan = await planner.decide(
        None, "竞品分析加法律风险", candidates, allow_self=True, auto_group=False,
    )

    assert plan.decision == "self"
    assert plan.chosen_ids == []


async def test_auto_group_off_still_honours_an_explicit_request(monkeypatch, candidates):
    """用户自己开口要组队：开关管的是「平台替你决定」，不是「你不能要求」。"""
    _stub_llm(monkeypatch, {
        "decision": "group", "agents": ["1", "2"], "coordinator": "1",
        "confidence": 0.9, "reason": "用户点名要组队", "group_name": "竞品与法务",
        "explicit_handoff": True,
    })
    plan = await planner.decide(
        None, "找几个智能体来做竞品分析和法律风险", candidates,
        allow_self=True, auto_group=False,
    )

    assert plan.decision == "group"
    assert plan.chosen_ids == ["i1", "i2"]
    assert plan.group_name == "竞品与法务"


async def test_auto_group_off_does_not_override_when_self_is_unavailable(
    monkeypatch, candidates,
):
    """self 不在枚举里（通用助手没就绪 / portal 链路）时不复核 —— 改了没有落点。"""
    _stub_llm(monkeypatch, {
        "decision": "single", "agents": ["1"], "confidence": 0.9,
        "explicit_handoff": False,
    })
    plan = await planner.decide(
        None, "做个报表", candidates, allow_self=False, auto_group=False,
    )

    assert plan.decision == "single"
    assert plan.chosen_ids == ["i1"]


async def test_auto_group_off_leaves_clarify_alone(monkeypatch, candidates):
    """开关只管「要不要建群」，不该顺手把反问也掐掉。"""
    _stub_llm(monkeypatch, {
        "decision": "clarify", "agents": [], "confidence": 0.6,
        "question": "你要的是季度还是年度？",
    })
    plan = await planner.decide(
        None, "做个同比", candidates,
        allow_self=True, allow_clarify=True, auto_group=False,
    )

    assert plan.decision == "clarify"
    assert plan.question == "你要的是季度还是年度？"
