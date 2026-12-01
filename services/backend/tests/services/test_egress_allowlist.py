"""出口白名单（P2-A）。

先记一条容易搞反的事实：`app/services/runtime/security.py` 里那个
`build_k8s_network_policy` 是**零调用方的死桩**（已删），真正在跑的是
`k8s/resource_builder.py` 的 `build_network_policy`。所以出口管控这一层从来
不是空的，只是**黑名单**模式：`0.0.0.0/0` 上开 80/443、抠掉内网段。这一项补的
是白名单模式。
"""

import pytest

from app.services.k8s.resource_builder import (
    _build_egress_rules,
    _contained_excepts,
    build_network_policy,
)


def _internet_rule(rules: list[dict]) -> dict:
    """对外那条规则 —— 唯一带 ipBlock 且不是宿主机 /32 放行的那条。"""
    blocks = [r for r in rules if any("ipBlock" in t for t in r["to"])]
    assert blocks, "没有对外规则"
    return blocks[-1]


# ── 默认：黑名单，行为不变 ────────────────────────────────

def test_without_an_allowlist_the_world_stays_open():
    rules = _build_egress_rules(
        peer_namespaces=[], deny_cidrs=["10.0.0.0/8"], allow_ports=[80, 443],
    )
    rule = _internet_rule(rules)

    assert rule["to"] == [{"ipBlock": {"cidr": "0.0.0.0/0", "except": ["10.0.0.0/8"]}}]
    assert rule["ports"] == [
        {"protocol": "TCP", "port": 80}, {"protocol": "TCP", "port": 443},
    ]


def test_empty_allowlist_entries_are_ignored():
    """配置项是逗号分隔的字符串，切出来常带空串。空串不该被当成一个网段。"""
    rules = _build_egress_rules(
        peer_namespaces=[], deny_cidrs=[], allow_ports=[443],
        allow_cidrs=["", "  "],
    )
    assert _internet_rule(rules)["to"] == [{"ipBlock": {"cidr": "0.0.0.0/0"}}]


# ── 白名单 ────────────────────────────────────────────────

def test_allowlist_replaces_the_world():
    rules = _build_egress_rules(
        peer_namespaces=[], deny_cidrs=[], allow_ports=[443],
        allow_cidrs=["203.0.113.0/24", "198.51.100.7/32"],
    )
    rule = _internet_rule(rules)

    assert rule["to"] == [
        {"ipBlock": {"cidr": "203.0.113.0/24"}},
        {"ipBlock": {"cidr": "198.51.100.7/32"}},
    ]
    # 没列的网段没有任何规则命中 —— NetworkPolicy 本来就是未匹配即拒绝。
    assert not any(
        t.get("ipBlock", {}).get("cidr") == "0.0.0.0/0"
        for r in rules for t in r["to"]
    )


def test_ports_still_apply_inside_the_allowlist():
    rules = _build_egress_rules(
        peer_namespaces=[], deny_cidrs=[], allow_ports=[443],
        allow_cidrs=["203.0.113.0/24"],
    )
    assert _internet_rule(rules)["ports"] == [{"protocol": "TCP", "port": 443}]


def test_platform_and_dns_survive_the_allowlist():
    """白名单收的是**对外**流量。收掉 DNS 或平台命名空间等于让实例彻底不可用。"""
    rules = _build_egress_rules(
        peer_namespaces=[], deny_cidrs=[], allow_ports=[443],
        allow_cidrs=["203.0.113.0/24"],
        platform_namespace="staffos-system",
    )
    flat = repr(rules)
    assert '"port": 53' in flat.replace("'", '"')
    assert "staffos-system" in flat


# ── deny 与 allow 相交时的 except ────────────────────────

def test_deny_inside_an_allowed_range_becomes_an_except():
    rules = _build_egress_rules(
        peer_namespaces=[], deny_cidrs=["203.0.113.128/25"], allow_ports=[443],
        allow_cidrs=["203.0.113.0/24"],
    )
    assert _internet_rule(rules)["to"] == [{
        "ipBlock": {"cidr": "203.0.113.0/24", "except": ["203.0.113.128/25"]},
    }]


def test_deny_outside_the_allowed_range_is_dropped():
    """K8s 要求 except 必须是 cidr 的子网，塞进不相干的段会让**整份策略**被拒。

    症状是部署卡在「配置网络策略」那一步，而不是策略悄悄放宽 —— 但一样是故障。
    """
    rules = _build_egress_rules(
        peer_namespaces=[], deny_cidrs=["10.0.0.0/8"], allow_ports=[443],
        allow_cidrs=["203.0.113.0/24"],
    )
    assert _internet_rule(rules)["to"] == [{"ipBlock": {"cidr": "203.0.113.0/24"}}]


@pytest.mark.parametrize("cidr, deny, kept", [
    ("203.0.113.0/24", ["203.0.113.0/25"], ["203.0.113.0/25"]),
    ("203.0.113.0/24", ["203.0.113.0/24"], ["203.0.113.0/24"]),  # 自身算子网
    ("203.0.113.0/25", ["203.0.113.0/24"], []),                  # 反过来不算
    ("0.0.0.0/0", ["10.0.0.0/8", "::1/128"], ["10.0.0.0/8"]),    # 跨协议族不算
    ("bad-cidr", ["10.0.0.0/8"], []),
    ("0.0.0.0/0", ["not-a-cidr"], []),
])
def test_contained_excepts(cidr, deny, kept):
    assert _contained_excepts(cidr, deny) == kept


# ── 端到端：整份 manifest ────────────────────────────────

def test_network_policy_carries_the_allowlist():
    np = build_network_policy(
        "inst-isolation", "ns-1", {"app": "x"}, [],
        egress_deny_cidrs=["10.0.0.0/8"],
        egress_allow_ports=[443],
        egress_allow_cidrs=["203.0.113.0/24"],
    )
    egress = np["spec"]["egress"]

    assert _internet_rule(egress)["to"] == [{"ipBlock": {"cidr": "203.0.113.0/24"}}]
    assert "Egress" in np["spec"]["policyTypes"]


def test_the_dead_stub_is_gone():
    """留着它就会有人以为出口管控是空的 —— 那句判断错了三个月。"""
    from app.services.runtime import security

    assert not hasattr(security, "build_k8s_network_policy")
    assert not hasattr(security, "SandboxPolicy")
