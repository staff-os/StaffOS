"""RuntimeSpec.default_env 的注入语义。

引擎默认环境变量是声明式的：改 RuntimeSpec 后新部署与重建都带上，存量实例不用写
数据迁移。这里锁住三件事——补得进去、补不覆盖实例自己的值、没声明的引擎不受影响。
"""

import dataclasses

import pytest

from app.services.deploy_service import _apply_runtime_default_env, _DeployContext
from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY, spec_of

# 内置引擎目前都没有声明 default_env，用一个替身引擎锁住注入语义。
STUB_RUNTIME = "stub-default-env"
STUB_KEY = "STUB_ENGINE_TIMEOUT_MS"


@pytest.fixture(autouse=True)
def _stub_runtime(monkeypatch):
    spec = dataclasses.replace(
        spec_of("openclaw"), runtime_id=STUB_RUNTIME,
        default_env=((STUB_KEY, "3600000"),),
    )
    monkeypatch.setitem(RUNTIME_REGISTRY._runtimes, STUB_RUNTIME, spec)


def _ctx(**over) -> _DeployContext:
    fields = dict(
        record_id="deploy-1",
        instance_id="instance-1",
        cluster_id="cluster-1",
        name="agent-1",
        namespace="ns-1",
        image_version="v1",
        replicas=1,
        cpu_request="100m",
        cpu_limit="500m",
        mem_request="256Mi",
        mem_limit="1Gi",
        storage_class=None,
        storage_size="20Gi",
        quota_cpu="1",
        quota_mem="1Gi",
        env_vars={"GATEWAY_TOKEN": "token"},
        advanced_config={},
        runtime=STUB_RUNTIME,
    )
    fields.update(over)
    return _DeployContext(**fields)


def test_declared_default_env_is_injected() -> None:
    """引擎声明的默认环境变量补进部署上下文。"""
    ctx = _ctx()
    _apply_runtime_default_env(ctx)

    assert ctx.env_vars[STUB_KEY] == "3600000"
    # 原有的键一个不能丢
    assert ctx.env_vars["GATEWAY_TOKEN"] == "token"


def test_instance_value_wins() -> None:
    """管理员在实例上显式配过的值说了算，默认值只兜底。"""
    ctx = _ctx(env_vars={STUB_KEY: "600000"})
    _apply_runtime_default_env(ctx)

    assert ctx.env_vars[STUB_KEY] == "600000"


def test_runtime_without_default_env_untouched() -> None:
    """没声明 default_env 的引擎不该凭空多出环境变量。"""
    assert spec_of("openclaw").default_env == ()

    ctx = _ctx(runtime="openclaw", env_vars={"GATEWAY_TOKEN": "token"})
    _apply_runtime_default_env(ctx)

    assert ctx.env_vars == {"GATEWAY_TOKEN": "token"}


def test_empty_env_vars() -> None:
    """env_vars 为 None 的实例（历史数据）也要能补上，而不是抛 TypeError。"""
    ctx = _ctx(env_vars=None)
    _apply_runtime_default_env(ctx)

    assert ctx.env_vars == {STUB_KEY: "3600000"}
