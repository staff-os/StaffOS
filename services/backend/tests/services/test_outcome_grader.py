"""Outcome grader（对位 Managed Agents 的 outcome / rubric）。

重点是三件事：**逐条打分对得回 rubric 原文**（模型漏返/乱序都不能让结论作废）、
**五值语义**（尤其 ``max_iterations_reached`` 与 ``needs_revision`` 的分界），
以及 **grader 不可用时按放行降级**（评估是增强项，不能把用户已拿到的结果卡住）。
"""

import pytest

from app.services import outcome_grader as og

_DELIVERABLE = og.Deliverable(text="做完了，报表见附件")


class _FakeLlm:
    """替掉 llm_internal.chat_json，记录 prompt 并按脚本返回。"""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, _db, system_prompt, user_content, **_kw):
        self.calls.append((system_prompt, user_content))
        return self.replies.pop(0) if self.replies else None


@pytest.fixture
def llm(monkeypatch):
    def _install(*replies):
        fake = _FakeLlm(*replies)
        monkeypatch.setattr(og.llm_internal, "chat_json", fake)
        return fake
    return _install


# ── 五值 ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_complete_delivery_is_satisfied(llm):
    llm({"complete": True})
    grade = await og.grade(None, objective="出一份报表", deliverable=_DELIVERABLE)

    assert grade.result is og.OutcomeResult.SATISFIED
    assert grade.done
    assert not grade.needs_closing_round
    assert grade.instruction == ""


@pytest.mark.asyncio
async def test_incomplete_delivery_asks_for_another_round(llm):
    llm({"complete": False, "instruction": "把三月份的数据补上"})
    grade = await og.grade(
        None, objective="出一份报表", deliverable=_DELIVERABLE,
        iteration=1, max_iterations=3,
    )

    assert grade.result is og.OutcomeResult.NEEDS_REVISION
    assert not grade.done
    assert grade.instruction == "把三月份的数据补上"


@pytest.mark.asyncio
async def test_last_iteration_reports_max_iterations_reached(llm):
    """轮次用尽时不是 needs_revision——调用方要据此跑一次收尾确认轮。"""
    llm({"complete": False, "instruction": "还差三月份"})
    grade = await og.grade(
        None, objective="出一份报表", deliverable=_DELIVERABLE,
        iteration=3, max_iterations=3,
    )

    assert grade.result is og.OutcomeResult.MAX_ITERATIONS_REACHED
    assert grade.done          # 不再按「补做」派活
    assert grade.needs_closing_round  # 但要多跑一次收尾


@pytest.mark.asyncio
async def test_rubric_that_does_not_match_the_delivery_is_failed(llm):
    """验收标准挂错任务时再做一轮也没用，要改的是标准本身。"""
    llm({"applicable": False, "complete": False, "instruction": "重做"})
    grade = await og.grade(
        None, objective="出一份报表", deliverable=_DELIVERABLE,
        rubric=["登录页支持短信验证码"],
    )

    assert grade.result is og.OutcomeResult.FAILED
    assert not grade.needs_closing_round
    assert grade.instruction == ""


def test_interrupted_is_constructed_by_the_caller():
    """grader 判不出「被中断」——它只看得到交付物。"""
    grade = og.interrupted()

    assert grade.result is og.OutcomeResult.INTERRUPTED
    assert grade.done


# ── 逐条打分 ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_rubric_items_are_mapped_back_to_their_original_text(llm):
    llm({
        "complete": True,
        "items": [
            {"index": 0, "met": True, "reason": "含 price 列"},
            {"index": 1, "met": False, "reason": "没有图表"},
        ],
    })
    grade = await og.grade(
        None, objective="出一份报表", deliverable=_DELIVERABLE,
        rubric=["CSV 含一个数值型 price 列", "附一张趋势图"],
    )

    assert [(v.text, v.met) for v in grade.items] == [
        ("CSV 含一个数值型 price 列", True),
        ("附一张趋势图", False),
    ]
    assert grade.items[1].reason == "没有图表"


@pytest.mark.asyncio
async def test_out_of_order_and_missing_item_scores_do_not_void_the_verdict(llm):
    """模型乱序、漏返、多返都只影响那一条：以 rubric 为准逐位对回去。"""
    llm({
        "complete": True,
        "items": [
            {"index": 2, "met": True},   # 多返的一条，没有对应 rubric
            {"index": 1, "met": True},   # 乱序
        ],
    })
    grade = await og.grade(
        None, objective="o", deliverable=_DELIVERABLE, rubric=["甲", "乙"],
    )

    # index=0 漏返 -> 说不清楚就是没做到
    assert [(v.text, v.met) for v in grade.items] == [("甲", False), ("乙", True)]


@pytest.mark.asyncio
async def test_garbage_item_entries_are_ignored(llm):
    llm({"complete": True, "items": [{"index": "x", "met": True}, "不是对象"]})
    grade = await og.grade(
        None, objective="o", deliverable=_DELIVERABLE, rubric=["甲"],
    )

    # index 解析不出来时按它在数组里的位置（0）落位；非对象条目直接丢掉
    assert grade.items[0].met is True


@pytest.mark.asyncio
async def test_no_rubric_degrades_to_whole_objective_judgement(llm):
    """rubric 为空是允许的——就是接上 grader 之前的行为。"""
    fake = llm({"complete": False, "instruction": "补数据"})
    grade = await og.grade(None, objective="出一份报表", deliverable=_DELIVERABLE)

    assert grade.items == ()
    assert "验收标准：（无，按目标整体判断）" in fake.calls[0][1]


@pytest.mark.asyncio
async def test_missing_instruction_falls_back_to_unmet_rubric_items(llm):
    """模型只说不达成、不说要补什么时，用没满足的条目顶上。"""
    llm({"complete": False, "items": [{"index": 0, "met": False}]})
    grade = await og.grade(
        None, objective="o", deliverable=_DELIVERABLE, rubric=["附一张趋势图"],
        iteration=1, max_iterations=3,
    )

    assert grade.result is og.OutcomeResult.NEEDS_REVISION
    assert "附一张趋势图" in grade.instruction


@pytest.mark.asyncio
async def test_incomplete_without_any_reason_passes_through(llm):
    """判了不达成却说不出要补什么，等于没结论——不能拿它去派新一轮。"""
    llm({"complete": False})
    grade = await og.grade(None, objective="o", deliverable=_DELIVERABLE)

    assert grade.result is og.OutcomeResult.SATISFIED
    assert grade.degraded


# ── prompt 的输入面 ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_grader_never_gets_web_tools(llm):
    """「不带 web 工具」不是靠 prompt 劝住的：走的就是无工具的一次性推理。

    这条钉的是链路——chat_json 只收 system/user 两段文本，没有 tools 参数可传。
    """
    fake = llm({"complete": True})
    await og.grade(None, objective="o", deliverable=_DELIVERABLE)

    system, user = fake.calls[0]
    assert "不能上网查证" in system
    assert isinstance(user, str)


@pytest.mark.asyncio
async def test_registered_artifacts_are_what_gets_graded(llm):
    fake = llm({"complete": True})
    await og.grade(
        None, objective="o",
        deliverable=og.Deliverable(
            text="见附件",
            artifacts=(
                og.ArtifactRef("report.csv", "text/csv", 1024),
                og.ArtifactRef("trend.png"),
            ),
        ),
    )

    user = fake.calls[0][1]
    assert "report.csv，text/csv，1024 字节" in user
    assert "trend.png" in user


@pytest.mark.asyncio
async def test_long_answers_are_truncated_before_grading(llm):
    fake = llm({"complete": True})
    await og.grade(
        None, objective="o",
        deliverable=og.Deliverable(text="甲" * (og.EXCERPT_CHARS + 500)),
    )

    assert "甲" * og.EXCERPT_CHARS in fake.calls[0][1]
    assert "甲" * (og.EXCERPT_CHARS + 1) not in fake.calls[0][1]


@pytest.mark.asyncio
async def test_artifact_list_is_capped(llm):
    fake = llm({"complete": True})
    await og.grade(
        None, objective="o",
        deliverable=og.Deliverable(
            text="见附件",
            artifacts=tuple(
                og.ArtifactRef(f"f{i}.txt") for i in range(og.ARTIFACT_LIMIT + 5)
            ),
        ),
    )

    assert "（另有 5 个未列出）" in fake.calls[0][1]


# ── 降级 ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_unavailable_grader_passes_the_delivery_through(llm):
    """评估是增强项：LLM 不可用不能把用户已经拿到的结果卡在那里。"""
    llm(None)
    grade = await og.grade(None, objective="o", deliverable=_DELIVERABLE)

    assert grade.result is og.OutcomeResult.SATISFIED
    assert grade.degraded


@pytest.mark.asyncio
async def test_empty_delivery_is_not_sent_to_the_grader(llm):
    """什么都没交就没得评，也别为此白花一次推理。"""
    fake = llm({"complete": False, "instruction": "重做"})
    grade = await og.grade(None, objective="o", deliverable=og.Deliverable())

    assert fake.calls == []
    assert grade.degraded


# ── 迭代上限 ──────────────────────────────────────────────────────

@pytest.mark.parametrize(("given", "want"), [
    (None, og.DEFAULT_MAX_ITERATIONS),
    (0, og.DEFAULT_MAX_ITERATIONS),
    (-3, og.DEFAULT_MAX_ITERATIONS),
    (1, 1),
    (5, 5),
    (999, og.MAX_ITERATIONS_CEILING),
])
def test_max_iterations_is_clamped(given, want):
    assert og.clamp_max_iterations(given) == want


def test_official_defaults_are_matched():
    assert og.DEFAULT_MAX_ITERATIONS == 3
    assert og.MAX_ITERATIONS_CEILING == 20


# ── 收尾确认轮 ────────────────────────────────────────────────────

def test_closing_instruction_says_it_is_the_last_round():
    grade = og.Grade(
        result=og.OutcomeResult.MAX_ITERATIONS_REACHED,
        instruction="还差三月份的数据",
    )
    text = og.closing_instruction(grade)

    assert "最后一轮" in text
    assert "还差三月份的数据" in text


def test_closing_instruction_falls_back_to_unmet_rubric_items():
    grade = og.Grade(
        result=og.OutcomeResult.MAX_ITERATIONS_REACHED,
        items=(
            og.RubricVerdict("含 price 列", met=True),
            og.RubricVerdict("附一张趋势图", met=False),
        ),
    )
    text = og.closing_instruction(grade)

    assert "附一张趋势图" in text
    assert "含 price 列" not in text
