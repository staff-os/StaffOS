"""部署链路解析网络策略的三层优先级。

用假的 db / ctx 把 ``_resolve_network_policy_settings`` 单独跑起来——它只做
「读三处配置、按优先级合并」这一件纯逻辑的事，不需要真库。

第一个用例是**等价性回归**：没绑环境时的输出必须与抽函数之前的行为一致。
"""

from types import SimpleNamespace

import pytest

from app.services import deploy_service


class _FakeResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _FakeDb:
    """只需要支持一次 ``execute(select(Instance)...)``。"""

    def __init__(self, instance=None):
        self._instance = instance
        self.execute_calls = 0

    async def execute(self, _stmt):
        self.execute_calls += 1
        return _FakeResult(self._instance)


_GLOBAL_CONFIG = {
    "egress_deny_cidrs": "10.0.0.0/8,172.16.0.0/12",
    "egress_allow_ports": "80,443",
    "ingress_allow_cidrs": "",
    "egress_allow_cidrs": "",
}


@pytest.fixture
def patch_config(monkeypatch):
    """替掉 config_service.get_config，返回一份可改的全局配置。"""
    store = dict(_GLOBAL_CONFIG)

    async def fake_get_config(key, _db):
        return store.get(key)

    import app.services.config_service as cs
    monkeypatch.setattr(cs, "get_config", fake_get_config)
    return store


@pytest.fixture
def patch_env(monkeypatch):
    """替掉 environment_service 的两个解析函数，默认「实例没绑环境」。"""
    state = {"resolved": None, "egress": None}

    async def fake_resolve_for_instance(_instance, _db):
        return state["resolved"]

    def fake_resolve_egress(_config):
        return state["egress"]

    import app.services.environment_service as es
    monkeypatch.setattr(es, "resolve_for_instance", fake_resolve_for_instance)
    monkeypatch.setattr(es, "resolve_egress", fake_resolve_egress)
    return state


def _ctx(advanced_config=None):
    return SimpleNamespace(
        instance_id="inst-1",
        advanced_config=advanced_config,
    )


@pytest.mark.asyncio
async def test_global_config_only(patch_config, patch_env):
    got = await deploy_service._resolve_network_policy_settings(_ctx(), _FakeDb())
    assert got == {
        "deny_cidrs": ["10.0.0.0/8", "172.16.0.0/12"],
        "allow_ports": [80, 443],
        "ingress_cidrs": [],
        # 空 = 黑名单口径。这是存量实例的行为，不能因为本次重构变掉。
        "egress_allow_cidrs": [],
    }


@pytest.mark.asyncio
async def test_instance_advanced_config_overrides_global(patch_config, patch_env):
    ctx = _ctx({"network": {"egress": {
        "allow_ports": [443],
        "allow_cidrs": ["203.0.113.0/24"],
    }}})
    got = await deploy_service._resolve_network_policy_settings(ctx, _FakeDb())
    assert got["allow_ports"] == [443]
    assert got["egress_allow_cidrs"] == ["203.0.113.0/24"]
    # 没被覆盖的键仍来自全局。
    assert got["deny_cidrs"] == ["10.0.0.0/8", "172.16.0.0/12"]


@pytest.mark.asyncio
async def test_environment_overrides_instance_advanced_config(patch_config, patch_env):
    env = SimpleNamespace(id="env-1", name="受限环境")
    patch_env["resolved"] = (env, object())
    patch_env["egress"] = {"allow_cidrs": ["198.51.100.0/24"]}

    ctx = _ctx({"network": {"egress": {"allow_cidrs": ["203.0.113.0/24"]}}})
    got = await deploy_service._resolve_network_policy_settings(
        ctx, _FakeDb(instance=SimpleNamespace(id="inst-1")),
    )
    # 环境是可复用、可审计的安全声明；逐实例手改不该压过它。
    assert got["egress_allow_cidrs"] == ["198.51.100.0/24"]


@pytest.mark.asyncio
async def test_environment_without_egress_opinion_leaves_lower_layers_alone(
    patch_config, patch_env,
):
    # unrestricted 环境、或白名单全是域名时 resolve_egress 返回 None。
    patch_env["resolved"] = (SimpleNamespace(id="env-1", name="开放环境"), object())
    patch_env["egress"] = None

    ctx = _ctx({"network": {"egress": {"allow_cidrs": ["203.0.113.0/24"]}}})
    got = await deploy_service._resolve_network_policy_settings(
        ctx, _FakeDb(instance=SimpleNamespace(id="inst-1")),
    )
    assert got["egress_allow_cidrs"] == ["203.0.113.0/24"]


@pytest.mark.asyncio
async def test_missing_instance_falls_back_to_lower_layers(patch_config, patch_env):
    # 实例查不到（并发删除等）不该让部署炸掉，退回前两层。
    got = await deploy_service._resolve_network_policy_settings(_ctx(), _FakeDb(instance=None))
    assert got["egress_allow_cidrs"] == []


@pytest.mark.asyncio
async def test_ports_parse_ignores_blanks(patch_config, patch_env):
    patch_config["egress_allow_ports"] = "80, 443, "
    got = await deploy_service._resolve_network_policy_settings(_ctx(), _FakeDb())
    assert got["allow_ports"] == [80, 443]
