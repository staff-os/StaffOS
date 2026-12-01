"""部署请求套用托管环境声明。

钉的是 ``_apply_environment_to_request`` 的四条语义：环境覆盖请求里的算力字段、
档位缺失时不猜、isolation 只在调用方没表态时生效、自托管环境什么都不动。
"""

from types import SimpleNamespace

import pytest

from app.schemas.deploy import DeployRequest
from app.schemas.environment import parse_config
from app.services import deploy_service


def _req(**kw):
    base = dict(cluster_id="cluster-a", name="小助手", runtime="qwenpaw")
    base.update(kw)
    return DeployRequest(**base)


_MEDIUM = SimpleNamespace(
    cpu_request="2000m", cpu_limit="4000m",
    mem_request="4Gi", mem_limit="8Gi",
    quota_cpu="4", quota_mem="8Gi",
)


@pytest.fixture
def patch_env(monkeypatch):
    """替掉环境与规格预设的查询，默认一份 cloud 环境 + medium 档位存在。"""
    state = {
        "env": SimpleNamespace(id="env-1", name="标准环境"),
        "config": parse_config({"type": "cloud"}),
        "preset": _MEDIUM,
    }

    async def fake_assert_assignable(_env_id, _db):
        return state["env"]

    def fake_parse(_env):
        return state["config"]

    async def fake_resolve_preset(spec_key, _db):
        return state["preset"] if spec_key else None

    import app.services.environment_service as es
    import app.services.spec_preset_service as sps
    monkeypatch.setattr(es, "assert_assignable", fake_assert_assignable)
    monkeypatch.setattr(es, "parse_environment_config", fake_parse)
    monkeypatch.setattr(sps, "resolve_preset", fake_resolve_preset)
    return state


@pytest.mark.asyncio
async def test_no_environment_leaves_request_untouched(patch_env):
    req = _req(cpu_limit="9000m", storage_size="123Gi")
    await deploy_service._apply_environment_to_request(req, object())
    assert req.cpu_limit == "9000m"
    assert req.storage_size == "123Gi"
    assert req.dedicated is None


@pytest.mark.asyncio
async def test_environment_overrides_request_spec(patch_env):
    patch_env["config"] = parse_config({
        "type": "cloud",
        "compute": {"spec_key": "medium", "storage_gi": 60},
    })
    # 请求里带着别的规格：环境是声明，压过一次性入参。
    req = _req(environment_id="env-1", cpu_limit="9000m", storage_size="123Gi")
    await deploy_service._apply_environment_to_request(req, object())
    assert req.cpu_limit == "4000m"
    assert req.mem_limit == "8Gi"
    assert req.storage_size == "60Gi"


@pytest.mark.asyncio
async def test_environment_cluster_wins_when_declared(patch_env):
    patch_env["config"] = parse_config({
        "type": "cloud", "compute": {"cluster_id": "cluster-b"},
    })
    req = _req(environment_id="env-1")
    await deploy_service._apply_environment_to_request(req, object())
    assert req.cluster_id == "cluster-b"


@pytest.mark.asyncio
async def test_environment_without_cluster_keeps_request_cluster(patch_env):
    req = _req(environment_id="env-1")
    await deploy_service._apply_environment_to_request(req, object())
    assert req.cluster_id == "cluster-a"


@pytest.mark.asyncio
async def test_missing_preset_keeps_request_spec_and_does_not_guess(patch_env):
    patch_env["preset"] = None
    req = _req(environment_id="env-1", cpu_limit="9000m")
    await deploy_service._apply_environment_to_request(req, object())
    # 悄悄换成某个固定档位会让人以为环境生效了。原样保留 + 一行日志。
    assert req.cpu_limit == "9000m"


@pytest.mark.asyncio
async def test_isolation_sets_dedicated_when_caller_is_silent(patch_env):
    patch_env["config"] = parse_config({
        "type": "cloud", "compute": {"isolation": "pooled"},
    })
    req = _req(environment_id="env-1")
    await deploy_service._apply_environment_to_request(req, object())
    assert req.dedicated is False


@pytest.mark.asyncio
async def test_isolated_environment_requests_a_dedicated_container(patch_env):
    patch_env["config"] = parse_config({
        "type": "cloud", "compute": {"isolation": "isolated"},
    })
    req = _req(environment_id="env-1")
    await deploy_service._apply_environment_to_request(req, object())
    assert req.dedicated is True


@pytest.mark.asyncio
async def test_explicit_dedicated_beats_environment_isolation(patch_env):
    # 显式 dedicated=True 的调用点（共享宿主自身、平台执行器）是硬约束，
    # 被环境改成客居会直接起不来。
    patch_env["config"] = parse_config({
        "type": "cloud", "compute": {"isolation": "pooled"},
    })
    req = _req(environment_id="env-1", dedicated=True)
    await deploy_service._apply_environment_to_request(req, object())
    assert req.dedicated is True


@pytest.mark.asyncio
async def test_self_hosted_environment_touches_nothing(patch_env):
    patch_env["config"] = parse_config({"type": "self_hosted", "runtime": "dataagent"})
    req = _req(environment_id="env-1", cpu_limit="9000m", storage_size="123Gi")
    await deploy_service._apply_environment_to_request(req, object())
    assert req.cpu_limit == "9000m"
    assert req.storage_size == "123Gi"
    assert req.dedicated is None
