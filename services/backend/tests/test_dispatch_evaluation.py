"""通用助手核查交付的判定逻辑。

核查夹在用户等待路径中间，"放行"这一侧的每个分支都必须成立：任何一次误判成
"没完成"都会白白多跑一轮委派，而核查本身不可用时更不能把已经拿到的结果卡住。

判定本身已经搬进 :mod:`app.services.outcome_grader`（独立上下文、无工具、五值），
这里钉的是**调度链路怎么用它**：追问循环的进出条件、以及轮次用尽时那一次收尾
确认轮。
"""

import asyncio
from types import SimpleNamespace

from app.services import outcome_grader as og
from app.services.dispatch import orchestrator


def _action(text: str = "已完成，见附件", files: list[str] | None = None) -> dict:
    return {
        "agent": "Coder",
        "instance_id": "inst-1",
        "text": text,
        "file_attachments": [{"name": n, "path": f"x/{n}"} for n in (files or [])],
    }


class _StubJson:
    """替身 chat_json：记录调用入参，返回预设结果。"""

    def __init__(self, result):
        self.result = result
        self.user_content = ""

    async def __call__(self, db, system_prompt, user_content, **kwargs):
        self.user_content = user_content
        return self.result


async def _evaluate(action, *, iteration=1, max_iterations=3):
    return await orchestrator._evaluate_delivery(
        None, "写个技能", action,
        iteration=iteration, max_iterations=max_iterations,
    )


async def test_evaluate_passes_when_complete(monkeypatch) -> None:
    stub = _StubJson({"complete": True, "missing": "", "instruction": ""})
    monkeypatch.setattr(orchestrator.llm_internal, "chat_json", stub)
    assert (await _evaluate(_action())).result is og.OutcomeResult.SATISFIED


async def test_evaluate_returns_instruction_when_incomplete(monkeypatch) -> None:
    stub = _StubJson({
        "complete": False, "missing": "缺 SKILL.md",
        "instruction": "补一个 SKILL.md 说明用法",
    })
    monkeypatch.setattr(orchestrator.llm_internal, "chat_json", stub)
    got = await _evaluate(_action())
    assert got.result is og.OutcomeResult.NEEDS_REVISION
    assert got.instruction == "补一个 SKILL.md 说明用法"


async def test_evaluate_falls_back_to_missing_when_no_instruction(monkeypatch) -> None:
    stub = _StubJson({"complete": False, "missing": "缺 SKILL.md", "instruction": ""})
    monkeypatch.setattr(orchestrator.llm_internal, "chat_json", stub)
    got = await _evaluate(_action())
    assert "缺 SKILL.md" in got.instruction


async def test_evaluate_passes_when_llm_unavailable(monkeypatch) -> None:
    """LLM 不可用（None）时放行 —— 核查是增强项，不能卡住已有结果。"""
    monkeypatch.setattr(orchestrator.llm_internal, "chat_json", _StubJson(None))
    got = await _evaluate(_action())
    assert got.result is og.OutcomeResult.SATISFIED
    assert got.degraded


async def test_evaluate_passes_when_verdict_is_incomplete_but_empty(monkeypatch) -> None:
    """判了没完成却说不出要补什么：没有可执行的追问指令，同样放行。"""
    stub = _StubJson({"complete": False, "missing": "", "instruction": ""})
    monkeypatch.setattr(orchestrator.llm_internal, "chat_json", stub)
    assert (await _evaluate(_action())).result is og.OutcomeResult.SATISFIED


async def test_evaluate_skips_empty_delivery(monkeypatch) -> None:
    """空交付轮不到核查（走的是 empty 状态，不进 delivered），不该白花一次调用。"""
    called = _StubJson({"complete": False, "instruction": "补一下"})
    monkeypatch.setattr(orchestrator.llm_internal, "chat_json", called)
    got = await _evaluate(_action("  "))
    assert got.result is og.OutcomeResult.SATISFIED
    assert called.user_content == ""


async def test_evaluate_prompt_carries_file_names(monkeypatch) -> None:
    """产物文件名要进核查上下文：只看正文会把「文件已生成」误判成没做。"""
    stub = _StubJson({"complete": True})
    monkeypatch.setattr(orchestrator.llm_internal, "chat_json", stub)
    await _evaluate(_action(files=["SKILL.md", "demo.py"]))
    assert "SKILL.md" in stub.user_content
    assert "demo.py" in stub.user_content


async def test_evaluate_last_iteration_reports_max_iterations_reached(monkeypatch) -> None:
    """轮次用尽时结论要能和「继续补做」分开，调用方才知道该收尾了。"""
    stub = _StubJson({"complete": False, "instruction": "补一个 SKILL.md"})
    monkeypatch.setattr(orchestrator.llm_internal, "chat_json", stub)
    got = await _evaluate(_action(), iteration=2, max_iterations=2)
    assert got.result is og.OutcomeResult.MAX_ITERATIONS_REACHED
    assert got.needs_closing_round


# ── 追问循环 ──────────────────────────────────────────────────────

def _followup_env(monkeypatch, *verdicts):
    """把追问循环的外部依赖全替掉，只留循环本身。

    返回派出去的 objective 列表 —— 追问轮次与内容都体现在它上面。
    """
    sent: list[str] = []
    seq = list(verdicts)

    async def _fake_evaluate(_db, _objective, _action, *, iteration, max_iterations):
        assert max_iterations == orchestrator._MAX_GRADE_ITERATIONS
        return seq[iteration - 1]

    async def _fake_delegate(_db, **kwargs):
        sent.append(kwargs["objective"])
        yield "data: x\n\n"

    monkeypatch.setattr(orchestrator, "_evaluate_delivery", _fake_evaluate)
    monkeypatch.setattr(orchestrator, "_delegate_one", _fake_delegate)
    return sent


async def _run_followup(monkeypatch, *verdicts) -> list[str]:
    sent = _followup_env(monkeypatch, *verdicts)
    actions = [{
        "instance_id": "inst-1", "status": orchestrator.DelegationStatus.ok.value,
        "text": "做完了", "file_attachments": [],
    }]
    run = SimpleNamespace(id="run-1", actions=[], budget_used={})
    db = SimpleNamespace(commit=_noop_commit)
    async for _sse in orchestrator._followup_rounds(
        db, run=run, emitter=None, index=0, instance_id="inst-1",
        candidate=None, objective="写个技能", solo=True,
        deadline=orchestrator.time.monotonic() + 3600,
        cancel_event=asyncio.Event(), actions=actions,
        budget={"input_tokens": 0, "output_tokens": 0, "delegations": 0},
    ):
        pass
    return sent


async def _noop_commit():
    return None


async def test_followup_stops_as_soon_as_the_delivery_is_satisfied(monkeypatch) -> None:
    sent = await _run_followup(monkeypatch, og.Grade(result=og.OutcomeResult.SATISFIED))
    assert sent == []


async def test_followup_does_not_retry_on_failed_rubric(monkeypatch) -> None:
    """rubric 与交付物不匹配时再做一轮也没用 —— 要改的是验收标准。"""
    sent = await _run_followup(monkeypatch, og.Grade(result=og.OutcomeResult.FAILED))
    assert sent == []


async def test_followup_sends_the_revision_instruction(monkeypatch) -> None:
    sent = await _run_followup(
        monkeypatch,
        og.Grade(result=og.OutcomeResult.NEEDS_REVISION, instruction="补 SKILL.md"),
        og.Grade(result=og.OutcomeResult.SATISFIED),
    )
    assert sent == ["补 SKILL.md"]


async def test_followup_runs_one_closing_round_then_stops(monkeypatch) -> None:
    """max_iterations_reached 要多跑一次收尾确认轮，而且那一轮不再评估。

    此前是轮次用完直接停手，用户拿到的是一份没人说过「还差什么」的半成品。
    """
    sent = await _run_followup(
        monkeypatch,
        og.Grade(result=og.OutcomeResult.NEEDS_REVISION, instruction="补 SKILL.md"),
        og.Grade(
            result=og.OutcomeResult.MAX_ITERATIONS_REACHED,
            instruction="还差 SKILL.md",
        ),
    )
    assert len(sent) == 2
    assert sent[0] == "补 SKILL.md"
    assert "最后一轮" in sent[1] and "还差 SKILL.md" in sent[1]


def test_closing_round_shares_the_delegation_budget() -> None:
    """收尾轮占一轮追问额度：接上 grader 不该把委派成本抬上去。"""
    assert orchestrator._MAX_GRADE_ITERATIONS == orchestrator._MAX_DELEGATION_ROUNDS - 1


def test_assignment_message_mentions_agent() -> None:
    assert orchestrator._assignment_message("Coder", "写个技能", None, True) == (
        "@Coder 请处理：写个技能"
    )


def test_assignment_message_carries_role_when_multi_agent() -> None:
    candidate = orchestrator.matcher.Candidate(
        instance_id="i1", name="Coder", description="负责代码实现",
        summary="", keywords=[], cluster_id="c1", online=True,
    )
    got = orchestrator._assignment_message("Coder", "写个技能", candidate, False)
    assert got == "@Coder（负责代码实现） 请处理：写个技能"
    # 单人时不带定位：只有一个人的时候「你的定位是」纯属噪声
    solo = orchestrator._assignment_message("Coder", "写个技能", candidate, True)
    assert solo == "@Coder 请处理：写个技能"


def test_skip_root_sweep_dir_excludes_group_and_session_dirs() -> None:
    assert orchestrator._skip_root_sweep_dir("group")
    assert orchestrator._skip_root_sweep_dir("11111111-2222-3333-4444-555555555555")
    assert not orchestrator._skip_root_sweep_dir("output")
