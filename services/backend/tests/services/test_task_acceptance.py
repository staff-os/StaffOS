"""验收标准的打分权与判定留痕（P2-B-2、P2-B-3）。

这里钉的是两件事：

- **被评的人不能给自己打勾**。智能体送来的 `done` 一律按库里的现值盖回去，
  真正推进它的是独立 grader（无会话历史、无工具）。人工不受限制。
- **判定的署名与理由谁都写不进来**。`judged_by` / `reason` 只由 grader 落库；
  一条能自己填的「grader 判定：已通过」等于没有判定。
"""

import json
from types import SimpleNamespace

import pytest

from app.schemas.workspace import AcceptanceItem
from app.services import outcome_grader as og, task_acceptance as ta, workspace_service as ws

# ── 收回打分权 ────────────────────────────────────────────────────

def _actor(monkeypatch, kind: str | None):
    def _get():
        return None if kind is None else SimpleNamespace(
            actor_type=kind, actor_id="x", actor_name="x",
        )
    monkeypatch.setattr("app.core.security.get_auth_actor", _get)


def _stored(*pairs) -> str:
    return json.dumps([{"text": t, "done": d} for t, d in pairs], ensure_ascii=False)


def test_agent_cannot_tick_a_box(monkeypatch):
    _actor(monkeypatch, "agent")

    out = ws._settle_acceptance_verdicts(
        _stored(("写完 CSV", False)),
        [AcceptanceItem(text="写完 CSV", done=True)],
    )

    assert [(i.text, i.done) for i in out] == [("写完 CSV", False)]


def test_agent_cannot_untick_one_either(monkeypatch):
    """反方向同样拦住：撤销一条已判定的标准是人的决定。"""
    _actor(monkeypatch, "agent")

    out = ws._settle_acceptance_verdicts(
        _stored(("写完 CSV", True)),
        [AcceptanceItem(text="写完 CSV", done=False)],
    )

    assert [(i.text, i.done) for i in out] == [("写完 CSV", True)]


def test_agent_may_still_edit_the_criteria_text(monkeypatch):
    """拆条、改措辞是正常的，拦的只是打勾。"""
    _actor(monkeypatch, "agent")

    out = ws._settle_acceptance_verdicts(
        _stored(("写完 CSV", True)),
        [
            AcceptanceItem(text="写完 CSV", done=True),
            AcceptanceItem(text="附一张趋势图", done=True),
        ],
    )

    assert [(i.text, i.done) for i in out] == [
        ("写完 CSV", True),        # 库里就是 True，留着
        ("附一张趋势图", False),    # 新增的条目库里没有，按未完成落地
    ]


def test_humans_are_not_restricted(monkeypatch):
    _actor(monkeypatch, "user")

    out = ws._settle_acceptance_verdicts(
        _stored(("写完 CSV", False)), [AcceptanceItem(text="写完 CSV", done=True)],
    )

    assert [(i.text, i.done) for i in out] == [("写完 CSV", True)]


def test_no_actor_context_is_treated_as_human(monkeypatch):
    """后台作业、定时任务这类没有请求上下文的路径不该被当成智能体拦下。"""
    _actor(monkeypatch, None)

    out = ws._settle_acceptance_verdicts(
        None, [AcceptanceItem(text="写完 CSV", done=True)],
    )

    assert [(i.text, i.done) for i in out] == [("写完 CSV", True)]


# ── 判定留痕写不进来 ──────────────────────────────────────────────

def _stored_judged(text, done, reason, judged_by="grader") -> str:
    return json.dumps(
        [{"text": text, "done": done, "reason": reason, "judged_by": judged_by}],
        ensure_ascii=False,
    )


@pytest.mark.parametrize("kind", ["agent", "user", None])
def test_nobody_can_write_the_verdict_trail(monkeypatch, kind):
    """能自己填的「grader 判定：已通过」等于没有判定——人也不行。"""
    _actor(monkeypatch, kind)

    out = ws._settle_acceptance_verdicts(
        _stored(("写完 CSV", False)),
        [AcceptanceItem(
            text="写完 CSV", done=False, judged_by="grader", reason="我说过了",
        )],
    )

    assert out[0].judged_by is None
    assert out[0].reason == ""


def test_the_stored_verdict_survives_an_unrelated_edit(monkeypatch):
    """智能体改别的字段时，grader 留下的理由不能被顺手抹掉。"""
    _actor(monkeypatch, "agent")

    out = ws._settle_acceptance_verdicts(
        _stored_judged("写完 CSV", True, "CSV 已附在交付里"),
        [AcceptanceItem(text="写完 CSV", done=False)],
    )

    assert (out[0].done, out[0].judged_by, out[0].reason) == (
        True, "grader", "CSV 已附在交付里",
    )


def test_a_human_flipping_the_box_drops_the_stale_reason(monkeypatch):
    """人工改判之后还挂着 grader 的旧理由，比没有理由更误导。"""
    _actor(monkeypatch, "user")

    out = ws._settle_acceptance_verdicts(
        _stored_judged("写完 CSV", True, "CSV 已附在交付里"),
        [AcceptanceItem(text="写完 CSV", done=False)],
    )

    assert (out[0].done, out[0].judged_by, out[0].reason) == (False, None, "")


def test_stored_verdicts_are_read_back_from_the_column():
    """库里那一列是自由文本，判定留痕要能原样读出来。"""
    items = ws._parse_acceptance(_stored_judged("写完 CSV", True, "对上了"))

    assert (items[0].judged_by, items[0].reason) == ("grader", "对上了")


# ── 判定写回 ──────────────────────────────────────────────────────

def test_verdicts_only_ever_tick_boxes_on():
    """判为不满足的保持原样：这一轮没提它不代表它没做，打回去是人的决定。"""
    items = [{"text": "甲", "done": True}, {"text": "乙", "done": False}]
    verdicts = (
        og.RubricVerdict("甲", met=False),
        og.RubricVerdict("乙", met=True),
    )

    assert ta._apply(items, verdicts) == [
        {"text": "甲", "done": True},
        {"text": "乙", "done": True, "judged_by": "grader", "reason": ""},
    ]


def test_verdict_for_an_unknown_criterion_is_ignored():
    items = [{"text": "甲", "done": False}]

    assert ta._apply(items, (og.RubricVerdict("别的", met=True),)) == [
        {"text": "甲", "done": False},
    ]


def test_extra_fields_on_a_criterion_survive():
    items = [{"text": "甲", "done": False, "note": "人工加的"}]

    assert ta._apply(items, (og.RubricVerdict("甲", met=True),)) == [
        {"text": "甲", "done": True, "note": "人工加的",
         "judged_by": "grader", "reason": ""},
    ]


def test_the_reason_lands_next_to_the_verdict():
    """光有一个布尔，用户看到打勾也不知道是谁打的、凭什么。"""
    items = [{"text": "甲", "done": False}]
    verdicts = (og.RubricVerdict("甲", met=True, reason="CSV 已附在交付里"),)

    assert ta._apply(items, verdicts) == [
        {"text": "甲", "done": True,
         "judged_by": "grader", "reason": "CSV 已附在交付里"},
    ]


def test_an_unmet_criterion_also_records_why():
    """「还差什么」正是用户要看的那句话，判为不满足时同样写。"""
    items = [{"text": "甲", "done": False}]
    verdicts = (og.RubricVerdict("甲", met=False, reason="只给了汇总，没有明细"),)

    assert ta._apply(items, verdicts) == [
        {"text": "甲", "done": False,
         "judged_by": "grader", "reason": "只给了汇总，没有明细"},
    ]


def test_an_already_ticked_criterion_is_left_untouched():
    """那个勾可能是人工打的，覆上 grader 的署名等于把功劳记错人。"""
    items = [{"text": "甲", "done": True}]
    verdicts = (og.RubricVerdict("甲", met=True, reason="grader 也认了"),)

    assert ta._apply(items, verdicts) == [{"text": "甲", "done": True}]


def test_an_overlong_reason_is_truncated():
    """留痕要塞进 AcceptanceItem.reason 的 500 字段约束里，否则整条读不回来。"""
    items = [{"text": "甲", "done": False}]
    verdicts = (og.RubricVerdict("甲", met=True, reason="乙" * (ta.REASON_MAX + 50)),)

    assert len(ta._apply(items, verdicts)[0]["reason"]) == ta.REASON_MAX


@pytest.mark.parametrize("raw", [None, "", "not json", '{"a": 1}', "[1, 2]", '[{"done": true}]'])
def test_broken_criteria_json_yields_nothing(raw):
    """形状坏了就当没有验收标准——不能因为解析失败把整轮收尾搞挂。"""
    assert ta._parse(raw) == []


def test_criteria_json_is_parsed_into_items():
    assert ta._parse('[{"text": "甲", "done": true}]') == [{"text": "甲", "done": True}]


# ── 触发条件 ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_nothing_delivered_means_nothing_to_grade():
    """空交付不评：没有可评的东西，还白花一次推理。"""
    emitter = SimpleNamespace(run_id="r1")

    got = await ta.grade_touched_tasks(
        emitter, workspace_id="w", session_id="s", instance_id="i",
        since=__import__("datetime").datetime.now(),
        deliverable=og.Deliverable(),
    )

    assert got == []


@pytest.mark.asyncio
async def test_no_instance_means_no_attribution(monkeypatch):
    """全局调度这类无实例场景没有可靠的归属判据，宁可不评。"""
    emitter = SimpleNamespace(run_id="r1")

    async def _boom(*a, **kw):
        raise AssertionError("不该走到查询")

    monkeypatch.setattr(ta, "_grade", _boom)
    got = await ta.grade_touched_tasks(
        emitter, workspace_id="w", session_id="s", instance_id=None,
        since=__import__("datetime").datetime.now(),
        deliverable=og.Deliverable(text="做完了"),
    )

    assert got == []


@pytest.mark.asyncio
async def test_failures_never_break_the_run(monkeypatch):
    """收尾路径是 best-effort：判定挂了不能把这一轮的回复一起带走。"""
    emitter = SimpleNamespace(run_id="r1")

    async def _boom(*a, **kw):
        raise RuntimeError("库连不上")

    monkeypatch.setattr(ta, "_grade", _boom)
    got = await ta.grade_touched_tasks(
        emitter, workspace_id="w", session_id="s", instance_id="i",
        since=__import__("datetime").datetime.now(),
        deliverable=og.Deliverable(text="做完了"),
    )

    assert got == []


def test_per_run_budget_is_bounded():
    """一个任务一次推理，收尾阶段用户还在等——必须有上界。"""
    assert 1 <= ta.MAX_TASKS_PER_RUN <= 5
