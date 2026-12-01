"""委派只能收窄，不能放宽 —— 审批档位的收敛规则。

关键前提：``approval_level`` 是 per-request 的，且 **outrank 子智能体自己
agent.json 里的默认值**。父级会话选了什么就会盖掉子智能体自己的设置，于是
「父级选 off」是唯一一处真实的放宽。
"""

from app.services.tunnel.adapter import (
    ALLOWED_APPROVAL_LEVELS,
    narrow_for_delegation,
    sanitize_approval_level,
)


def test_strict_propagates():
    """最严的一档，下发只会收窄。"""
    assert narrow_for_delegation("strict") == "strict"


def test_smart_propagates():
    assert narrow_for_delegation("smart") == "smart"


def test_off_is_never_propagated():
    """这是整条规则存在的理由。

    一个被配成 strict 的财务员工，不该因为调用方这轮选了「从不询问」而在委派里
    变成不询问。省略之后引擎回落到它自己的默认（比 off 严格）。
    """
    assert narrow_for_delegation("off") == ""


def test_empty_stays_empty():
    """父级本来就没选，语义就是各自用各自的默认。"""
    assert narrow_for_delegation("") == ""
    assert narrow_for_delegation(None) == ""


def test_unknown_level_is_dropped():
    """非法值走 sanitize 那套：丢弃而不是报错，失败方向是安全的。"""
    assert narrow_for_delegation("yolo") == ""


def test_case_and_whitespace_normalised():
    assert narrow_for_delegation("  STRICT ") == "strict"


def test_result_is_always_a_legal_value():
    """下发前的最后一道口子，出去的东西必须是引擎认得的。"""
    for v in ("strict", "smart", "off", "", None, "nonsense", " Smart "):
        out = narrow_for_delegation(v)
        assert out == "" or out in ALLOWED_APPROVAL_LEVELS


def test_never_looser_than_what_sanitize_would_give():
    """收敛只会更严或相等，不会把一个合法档位换成更松的另一档。"""
    strictness = {"": 0, "off": 0, "smart": 1, "strict": 2}
    for v in ("strict", "smart", "off", ""):
        plain = sanitize_approval_level(v)
        narrowed = narrow_for_delegation(v)
        # off -> "" 这一步在这张表上是平的（都记 0），因为「引擎的 agent 默认」
        # 严格程度我们读不到，只知道它比 off 严格。规则要保证的是不下降。
        assert strictness[narrowed] >= strictness[plain]


def test_only_off_is_special_cased():
    """规则要窄。把 smart 也拦掉会让父级的选择在委派里失效，那是另一种错。"""
    unchanged = [v for v in ALLOWED_APPROVAL_LEVELS if narrow_for_delegation(v) == v]
    assert set(unchanged) == {"smart", "strict"}
