"""内部推理的超时必须从配置派生，不能写死绝对秒数。

踩过的坑：``LLM_INTERNAL_TIMEOUT_S`` 调大了，线上却毫无变化 —— 因为**每一个**
调用方都传着自己的 ``timeout=12.0`` 之类，那个配置项一处也没生效。而超时的表现
是静默降级（分诊退回规则匹配、标题退回截断首问），没人会发现它其实一直在超时。

所以这里锁两件事：各处的超时常量确实是三档之一，以及新的调用点不能再写字面量。
"""

import ast
import pathlib

from app.services import (
    llm_internal,
    memory_consolidation_service,
    outcome_grader,
    title_summary_service,
)
from app.services.dispatch import orchestrator
from app.services.triage import capability_profile, planner

_APP_DIR = pathlib.Path(llm_internal.__file__).resolve().parents[1]

# 会替调用方发起 HTTP 的入口。它们的 timeout 实参是本文件要管的东西。
_ENTRYPOINTS = {"chat_completion", "chat_completion_ex", "chat_json", "chat_json_ex"}


def test_tiers_are_ordered() -> None:
    """交互档 ≤ 后台档 ≤ 长文档。乱序意味着分档名不副实。"""
    assert llm_internal.INTERACTIVE_TIMEOUT_S <= llm_internal.DEFAULT_TIMEOUT_S
    assert llm_internal.DEFAULT_TIMEOUT_S <= llm_internal.LONG_TIMEOUT_S


def test_every_call_site_uses_a_tier() -> None:
    """已知调用点的超时常量都取自三档，没有自定的绝对值。"""
    tiers = {
        llm_internal.DEFAULT_TIMEOUT_S,
        llm_internal.INTERACTIVE_TIMEOUT_S,
        llm_internal.LONG_TIMEOUT_S,
    }
    actual = {
        "triage_planner": planner._LLM_TIMEOUT_S,
        "capability_profile": capability_profile._LLM_TIMEOUT_S,
        "title_summary": title_summary_service._TIMEOUT_S,
        "dispatch_summary": orchestrator._SUMMARY_TIMEOUT_S,
        "dispatch_fallback": orchestrator._FALLBACK_TIMEOUT_S,
        # 交付核查的超时随判定一起搬进了 outcome_grader（P2-B）
        "outcome_grade": outcome_grader._TIMEOUT_S,
        "memory_consolidation": memory_consolidation_service._TIMEOUT_S,
        "dispatch_brief": orchestrator._BRIEF_TIMEOUT_S,
    }
    assert {k: v for k, v in actual.items() if v not in tiers} == {}


def test_profile_budget_exceeds_a_single_generation() -> None:
    """整体预算必须留得下一次生成，否则单次超时那一档永远轮不到。"""
    assert capability_profile._ENSURE_BUDGET_S > capability_profile._LLM_TIMEOUT_S


def test_no_hardcoded_timeout_reaches_llm_internal() -> None:
    """扫全仓：没有谁给内部推理传字面量超时。

    常量身份那条只覆盖今天已知的调用点，新加一个照样能写死；这条管的是以后。
    """
    offenders: list[str] = []
    for path in _APP_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if not (isinstance(fn, ast.Attribute) and fn.attr in _ENTRYPOINTS):
                continue
            for kw in node.keywords:
                if kw.arg == "timeout" and isinstance(kw.value, ast.Constant):
                    offenders.append(
                        f"{path.relative_to(_APP_DIR)}:{node.lineno} "
                        f"timeout={kw.value.value}"
                    )
    assert offenders == []
