"""澄清反问：问一句、把答案接回来、别问第三次。

这条路的价值全在**接力**上 —— 用户答的是「要中文的」，单看这四个字既召不回候选
也判不出该谁做。上一轮的目标必须跟着答案一起进下一轮，否则问了也白问。

三处硬边界钉在这里：
- 反问只在 dispatch 链路开放，且降级路径上从不出现（LLM 都不可用了，问一句只会
  换来第二轮同样的不可用）；
- 硬上限 2 轮，到顶不是"拿到 clarify 再拒绝"而是**不给这个选项**，同时要求模型
  把补上的假设说出口；
- 只接**最近一条** run 的反问，中间隔了别的就算晾下了。
"""

from app.models.dispatch_run import DispatchRun, DispatchState
from app.schemas.triage import CLARIFY_MAX_ROUNDS, QUESTION_MAX, TriagePlan
from app.services import llm_internal
from app.services.dispatch import orchestrator
from app.services.triage import matcher, planner


def _candidate(name: str = "文档专员", iid: str = "i1") -> matcher.Candidate:
    return matcher.Candidate(
        instance_id=iid, name=name, description="", summary="",
        keywords=[], cluster_id="c1", online=True,
    )


def _stub_llm(monkeypatch, payload: dict) -> dict:
    """接住 decide 的那次调用。**必须打在 chat_json_ex 上** —— 打在 chat_json 上
    的话 decide 会静默走降级，断言全绿而什么都没测到。"""
    seen: dict = {}

    async def _fake(db, system, user, **kwargs):
        seen["system"] = system
        seen["user"] = user
        return payload, None

    monkeypatch.setattr(llm_internal, "chat_json_ex", _fake)
    return seen


# ── prompt 的两个开关 ────────────────────────────────────────────


def test_prompt_omits_clarify_when_not_allowed() -> None:
    prompt = planner._system_prompt(True, False)
    assert "clarify" not in prompt
    assert '"question"' not in prompt


def test_prompt_offers_clarify_when_allowed() -> None:
    prompt = planner._system_prompt(True, True)
    assert "self|clarify|single|group|ask" in prompt
    assert '"question"' in prompt


def test_prompt_demands_a_stated_assumption_once_clarify_is_spent() -> None:
    """问不了了就得把「我按什么理解来做」说出口，否则用户不知道该不该打断。"""
    prompt = planner._system_prompt(True, False)
    assert "我按" in prompt and "不能再反问" in prompt
    # 还能问的时候不该有这句：它会把模型往「先做再说」上推
    assert "不能再反问" not in planner._system_prompt(True, True)


# ── decide 的 clarify 分支 ───────────────────────────────────────


async def test_clarify_returns_the_question(monkeypatch) -> None:
    _stub_llm(monkeypatch, {
        "decision": "clarify", "agents": [], "confidence": 0.4,
        "reason": "不知道导进哪个系统", "question": "你是要导进 CRM 还是 ERP？",
    })
    plan = await planner.decide(
        None, "把这批数据导进系统", [_candidate()],
        allow_self=True, allow_clarify=True,
    )
    assert plan.decision == "clarify"
    assert plan.question == "你是要导进 CRM 还是 ERP？"
    assert plan.chosen_ids == []
    assert plan.needs_confirm is False


async def test_clarify_without_a_question_degrades(monkeypatch) -> None:
    """「我需要更多信息」但不说要什么，比不问更差 —— 用户对着它无从下手。"""
    _stub_llm(monkeypatch, {
        "decision": "clarify", "agents": [], "confidence": 0.4,
        "reason": "信息不足", "question": "   ",
    })
    plan = await planner.decide(
        None, "帮我弄一下", [_candidate()],
        allow_self=True, allow_clarify=True,
    )
    assert plan.decision == "self"


async def test_clarify_ignored_when_not_allowed(monkeypatch) -> None:
    """轮次到顶了模型还想问：当成「这轮判断不出来」按降级走。"""
    _stub_llm(monkeypatch, {
        "decision": "clarify", "agents": [], "confidence": 0.4,
        "reason": "还是不清楚", "question": "那到底要哪个？",
    })
    plan = await planner.decide(
        None, "把这批数据导进系统", [_candidate()],
        allow_self=True, allow_clarify=False,
    )
    assert plan.decision == "self"
    assert plan.question == ""


async def test_question_is_truncated(monkeypatch) -> None:
    _stub_llm(monkeypatch, {
        "decision": "clarify", "agents": [], "confidence": 0.4,
        "reason": "r", "question": "问" * (QUESTION_MAX + 50),
    })
    plan = await planner.decide(
        None, "x", [_candidate()], allow_self=True, allow_clarify=True,
    )
    assert len(plan.question) == QUESTION_MAX


async def test_llm_failure_never_yields_clarify(monkeypatch) -> None:
    """降级路径上不能出现反问：LLM 都不可用了，再问一轮还是不可用，用户白等。"""
    async def _fail(db, system, user, **kwargs):
        return None, llm_internal.LlmFailure.timeout

    monkeypatch.setattr(llm_internal, "chat_json_ex", _fail)
    plan = await planner.decide(
        None, "把这批数据导进系统", [_candidate()],
        allow_self=True, allow_clarify=True,
    )
    assert plan.decision == "self"


# ── route_of ────────────────────────────────────────────────────


def test_route_of_clarify() -> None:
    plan = TriagePlan(decision="clarify", question="要中文还是英文？")
    assert orchestrator.route_of(plan) == "clarify"


def test_route_of_clarify_without_question_falls_through() -> None:
    """没有问题的反问是个死局 —— 用户看不到该答什么，流却停着。"""
    plan = TriagePlan(decision="clarify", question="")
    assert orchestrator.route_of(plan) == "self"


# ── 轮次计数与接力 ──────────────────────────────────────────────


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return list(self._rows)


class FakeSession:
    """按查询选的是实体还是 state 列分流，模拟 dispatch_runs 的倒序结果。

    *runs* 按**从新到旧**排（与 ``order_by(created_at.desc())`` 一致）。
    """

    def __init__(self, runs: list[DispatchRun]):
        self.runs = runs
        self.commits = 0

    async def commit(self):
        self.commits += 1

    async def execute(self, statement, *_args, **_kwargs):
        wants_entity = statement.column_descriptions[0]["name"] == "DispatchRun"
        rows = self.runs if wants_entity else [r.state for r in self.runs]
        return _Result(rows)


def _run(state: str, *, rid="r1", objective="导数据", question="") -> DispatchRun:
    return DispatchRun(
        id=rid, user_id="u1", session_id="s1", objective=objective,
        state=state, clarify_question=question,
    )


async def test_rounds_counts_consecutive_clarifications() -> None:
    db = FakeSession([
        _run(DispatchState.clarifying, rid="r3"),
        _run(DispatchState.clarified, rid="r2"),
        _run(DispatchState.done, rid="r1"),
    ])
    assert await orchestrator._clarify_rounds(db, "s1", exclude_id="now") == 2


async def test_rounds_reset_after_a_completed_turn() -> None:
    """中间办成过一件事，新的需求该拿回完整额度，而不是被上一件事的历史扣着。"""
    db = FakeSession([
        _run(DispatchState.done, rid="r2"),
        _run(DispatchState.clarified, rid="r1"),
    ])
    assert await orchestrator._clarify_rounds(db, "s1", exclude_id="now") == 0


async def test_rounds_cap_is_reachable() -> None:
    """到顶就是到顶：额度用完时 start 会关掉 allow_clarify。"""
    db = FakeSession([_run(DispatchState.clarified, rid=f"r{i}") for i in range(5)])
    assert await orchestrator._clarify_rounds(db, "s1", exclude_id="now") >= CLARIFY_MAX_ROUNDS


async def test_absorb_merges_question_and_answer() -> None:
    pending = _run(
        DispatchState.clarifying, objective="把这批数据导进系统",
        question="你是要导进 CRM 还是 ERP？",
    )
    db = FakeSession([pending])

    merged = await orchestrator._absorb_clarification(db, "s1", "ERP，用中文字段名")

    # 三样都得在：只带答案的话，召回与决策拿到的是「ERP，用中文字段名」
    assert "把这批数据导进系统" in merged
    assert "你是要导进 CRM 还是 ERP？" in merged
    assert "ERP，用中文字段名" in merged
    # 那条 run 的使命完成了，转终态并留下可读的收口
    assert pending.state == DispatchState.clarified
    assert pending.summary == "需求澄清已回答"


async def test_absorb_skips_when_last_run_is_not_a_question() -> None:
    """最近一条不是反问：说明那句问话已经被晾下了，硬接会把不相干的问答拼进目标。"""
    db = FakeSession([
        _run(DispatchState.done, rid="r2"),
        _run(DispatchState.clarifying, rid="r1", question="要中文还是英文？"),
    ])
    answer = "再帮我看看别的"
    assert await orchestrator._absorb_clarification(db, "s1", answer) == answer


async def test_absorb_is_a_noop_on_a_fresh_session() -> None:
    db = FakeSession([])
    assert await orchestrator._absorb_clarification(db, "s1", "你好") == "你好"


# ── 停在反问上的那一轮 ──────────────────────────────────────────


async def test_ask_clarification_parks_the_run(monkeypatch) -> None:
    """问完就收流：这一轮的活确实干完了，接力棒靠 clarifying 状态传递。"""
    run = _run(DispatchState.planning)
    db = FakeSession([run])
    emitted: list[str] = []

    class _Emitter:
        async def plan_updated(self, steps):
            return "plan"

        async def step_started(self, sid):
            return "start"

        async def message_delta(self, chunk):
            emitted.append(chunk)
            return "delta"

        async def step_completed(self, sid, **kwargs):
            return "step"

        async def flush(self):
            emitted.append("<flush>")

        async def run_completed(self, **kwargs):
            emitted.append("<completed>")
            return "done"

    plan = TriagePlan(
        decision="clarify", question="你是要导进 CRM 还是 ERP？", reason="不知道哪个系统",
    )
    out = [
        sse async for sse in orchestrator._ask_clarification(
            db, run=run, emitter=_Emitter(), plan=plan,
        )
    ]

    assert run.state == DispatchState.clarifying
    assert run.clarify_question == "你是要导进 CRM 还是 ERP？"
    assert "你是要导进 CRM 还是 ERP？" in "".join(
        c for c in emitted if not c.startswith("<")
    )
    # flush 必须在收流之前：下一句 commit 会把攒着的 delta 一起带走，不对齐
    # last_event_id 的话这条 run 的事件号就跟表里对不上了
    assert emitted.index("<flush>") < emitted.index("<completed>")
    assert any("clarify" in sse for sse in out)


def test_clarify_max_rounds_is_sane() -> None:
    """反复盘问比让用户在候选列表里点一次更烦（UX 方案 §2.1）。"""
    assert 1 <= CLARIFY_MAX_ROUNDS <= 2
