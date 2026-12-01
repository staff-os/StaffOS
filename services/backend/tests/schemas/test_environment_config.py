"""托管环境 config 的校验与派生逻辑。

这些用例钉的是**与 Managed Agents 对齐的语义**，不是实现细节：哪些输入必须被拒、
哪些 allowed_hosts 真的会落进 NetworkPolicy、哪些只是声明。改动它们等于改动
对外承诺，要连 ``app/schemas/environment.py`` 的说明一起改。
"""

import pytest
from pydantic import ValidationError

from app.schemas.environment import (
    CloudConfig,
    LimitedNetwork,
    PackagesSpec,
    SelfHostedConfig,
    compute_config_hash,
    describe_enforcement,
    is_ip_or_cidr,
    parse_config,
)
from app.services.environment_service import resolve_compute, resolve_egress

# ── 判别联合 ──────────────────────────────────────────────


def test_cloud_is_the_default_shape():
    cfg = parse_config({"type": "cloud"})
    assert isinstance(cfg, CloudConfig)
    # 官方的默认网络模式是 unrestricted，我们照做。
    assert cfg.networking.type == "unrestricted"
    assert cfg.compute.provider == "k8s"
    assert cfg.compute.isolation == "isolated"
    assert cfg.packages.is_empty()


def test_self_hosted_requires_runtime():
    cfg = parse_config({"type": "self_hosted", "runtime": "dataagent"})
    assert isinstance(cfg, SelfHostedConfig)
    with pytest.raises(ValidationError):
        parse_config({"type": "self_hosted"})


def test_unknown_type_is_rejected():
    with pytest.raises(ValidationError):
        parse_config({"type": "on_prem"})


# ── packages ─────────────────────────────────────────────


def test_manifest_is_alphabetical_and_skips_empty_managers():
    pkgs = PackagesSpec(pip=["pandas"], apt=["graphviz"], npm=["express@4.18.0"])
    # 官方：多个包管理器按字母顺序运行。清单的顺序就是执行顺序。
    assert [m["manager"] for m in pkgs.as_manifest()] == ["apt", "npm", "pip"]


def test_package_name_with_whitespace_is_rejected():
    with pytest.raises(ValidationError):
        PackagesSpec(pip=["pandas numpy"])


def test_pinned_versions_survive_untouched():
    # 三种固定写法各家不同，schema 不该替包管理器做判断。
    pkgs = PackagesSpec(pip=["sqlalchemy==2.0.30"], npm=["express@4.18.0"], gem=["rails:7.1.0"])
    assert pkgs.pip == ["sqlalchemy==2.0.30"]
    assert pkgs.npm == ["express@4.18.0"]
    assert pkgs.gem == ["rails:7.1.0"]


def test_packages_under_limited_network_need_package_manager_access():
    # 官方原话：即使注册源主机已列在 allowed_hosts 里，未开此开关也返回 400。
    with pytest.raises(ValidationError):
        parse_config({
            "type": "cloud",
            "packages": {"pip": ["pandas"]},
            "networking": {"type": "limited", "allowed_hosts": ["pypi.org"]},
        })

    ok = parse_config({
        "type": "cloud",
        "packages": {"pip": ["pandas"]},
        "networking": {
            "type": "limited",
            "allowed_hosts": ["pypi.org"],
            "allow_package_managers": True,
        },
    })
    assert ok.packages.pip == ["pandas"]


def test_packages_under_unrestricted_network_need_no_switch():
    cfg = parse_config({"type": "cloud", "packages": {"pip": ["pandas"]}})
    assert cfg.packages.pip == ["pandas"]


# ── allowed_hosts 的形态校验 ──────────────────────────────


@pytest.mark.parametrize("bad", [
    "https://api.example.com",   # 带协议
    "api.example.com:8443",      # 带端口
    "api.example.com/v1",        # 带路径
])
def test_allowed_hosts_rejects_urls(bad):
    with pytest.raises(ValidationError):
        LimitedNetwork(allowed_hosts=[bad])


@pytest.mark.parametrize("good", [
    "api.example.com",
    "*.example.com",
    "198.51.100.170",
    "198.51.100.0/24",
])
def test_allowed_hosts_accepts_bare_hosts_and_cidrs(good):
    assert LimitedNetwork(allowed_hosts=[good]).allowed_hosts == [good]


def test_empty_allowlist_is_rejected():
    # 空白名单等于断网。当成配置事故拦下，而不是等智能体起来后一个请求都发不出去。
    with pytest.raises(ValidationError):
        LimitedNetwork(allowed_hosts=[])


def test_limited_switches_default_to_closed():
    net = LimitedNetwork(allowed_hosts=["a.example.com"])
    assert net.allow_mcp_servers is False
    assert net.allow_package_managers is False


def test_is_ip_or_cidr_splits_the_two_families():
    assert is_ip_or_cidr("10.0.0.0/8")
    assert is_ip_or_cidr("192.168.1.1")
    assert not is_ip_or_cidr("example.com")
    assert not is_ip_or_cidr("*.example.com")


# ── 强制范围的回显 ────────────────────────────────────────


def test_unrestricted_reports_no_enforcement_detail():
    e = describe_enforcement(parse_config({"type": "cloud"}))
    assert e.mode == "unrestricted"
    assert e.enforced_cidrs == []
    assert e.unenforced_hosts == []


def test_limited_splits_cidrs_from_domains():
    cfg = parse_config({
        "type": "cloud",
        "networking": {
            "type": "limited",
            "allowed_hosts": ["api.example.com", "198.51.100.0/24", "*.corp.internal"],
        },
    })
    e = describe_enforcement(cfg)
    assert e.enforced_cidrs == ["198.51.100.0/24"]
    # 域名进不了 NetworkPolicy，必须如实回显 —— 不回显就等于假装收窄了。
    assert e.unenforced_hosts == ["api.example.com", "*.corp.internal"]
    assert e.note


def test_all_cidr_allowlist_has_nothing_unenforced():
    cfg = parse_config({
        "type": "cloud",
        "networking": {"type": "limited", "allowed_hosts": ["198.51.100.0/24"]},
    })
    e = describe_enforcement(cfg)
    assert e.unenforced_hosts == []
    assert e.note is None


def test_self_hosted_enforces_nothing_even_for_cidrs():
    cfg = parse_config({
        "type": "self_hosted",
        "runtime": "dataagent",
        "networking": {"type": "limited", "allowed_hosts": ["198.51.100.0/24"]},
    })
    e = describe_enforcement(cfg)
    assert e.enforced_cidrs == []
    assert e.unenforced_hosts == ["198.51.100.0/24"]


# ── 部署链路的解析 ────────────────────────────────────────


def test_unrestricted_leaves_egress_to_global_config():
    # None = 「这份环境对出口没有意见」，调用方沿用既有全局配置。
    assert resolve_egress(parse_config({"type": "cloud"})) is None


def test_limited_with_cidrs_switches_to_allowlist():
    cfg = parse_config({
        "type": "cloud",
        "networking": {"type": "limited", "allowed_hosts": ["198.51.100.0/24", "api.example.com"]},
    })
    assert resolve_egress(cfg) == {"allow_cidrs": ["198.51.100.0/24"]}


def test_domain_only_allowlist_does_not_produce_empty_allowlist():
    # 关键回归：空 allow_cidrs 会被下游当成「没配白名单」而全放行，比声明的还宽。
    # 宁可返回 None（沿用全局），也不能产出一个空列表。
    cfg = parse_config({
        "type": "cloud",
        "networking": {"type": "limited", "allowed_hosts": ["api.example.com"]},
    })
    assert resolve_egress(cfg) is None


def test_self_hosted_never_produces_egress_rules():
    cfg = parse_config({
        "type": "self_hosted",
        "runtime": "dataagent",
        "networking": {"type": "limited", "allowed_hosts": ["198.51.100.0/24"]},
    })
    assert resolve_egress(cfg) is None


def test_resolve_compute_maps_onto_deploy_params():
    cfg = parse_config({
        "type": "cloud",
        "compute": {
            "provider": "docker", "spec_key": "large",
            "storage_gi": 80, "isolation": "pooled",
        },
    })
    assert resolve_compute(cfg) == {
        "compute_provider": "docker",
        "cluster_id": None,
        "spec_key": "large",
        "storage_size": "80Gi",
        "isolation": "pooled",
    }


def test_self_hosted_has_no_compute_section():
    assert resolve_compute(parse_config({"type": "self_hosted", "runtime": "hermes"})) is None


# ── config_hash ──────────────────────────────────────────


def test_hash_ignores_key_order():
    a = compute_config_hash({"type": "cloud", "networking": {"type": "unrestricted"}})
    b = compute_config_hash({"networking": {"type": "unrestricted"}, "type": "cloud"})
    assert a == b


def test_hash_changes_when_packages_change():
    base = parse_config({"type": "cloud"}).model_dump(mode="json")
    with_pkg = parse_config({"type": "cloud", "packages": {"pip": ["pandas"]}}).model_dump(mode="json")
    assert compute_config_hash(base) != compute_config_hash(with_pkg)
