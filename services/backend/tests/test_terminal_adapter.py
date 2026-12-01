"""终端模块单元测试（不依赖 docker / DB）。"""

from __future__ import annotations

import pytest

from app.schemas.instance import InstanceInfo
from app.services.terminal import docker_exec
from app.services.terminal.adapter import (
    DockerTerminalAdapter,
    K8sTerminalAdapter,
    get_terminal_adapter,
    is_terminal_supported,
)
from app.services.terminal.docker_exec import (
    TerminalQuotaExceeded,
    _acquire_slot,
    _release_slot,
    get_active_session_count,
)


def _make_instance(compute_provider: str = "docker", slug: str = "agent-abc"):
    class _FakeInstance:
        pass

    inst = _FakeInstance()
    inst.id = "inst-1"
    inst.slug = slug
    inst.compute_provider = compute_provider
    inst.org_id = "org-1"
    return inst


# ── docker_exec 模块级并发配额 ────────────────────────────

def test_quota_slot_acquire_and_release(monkeypatch):
    monkeypatch.setattr(docker_exec, "_active_sessions", {})
    _acquire_slot("i1", max_sessions=2)
    _acquire_slot("i1", max_sessions=2)
    assert get_active_session_count("i1") == 2

    with pytest.raises(TerminalQuotaExceeded):
        _acquire_slot("i1", max_sessions=2)

    _release_slot("i1")
    assert get_active_session_count("i1") == 1
    _release_slot("i1")
    assert get_active_session_count("i1") == 0
    # 过度释放安全
    _release_slot("i1")
    assert get_active_session_count("i1") == 0


def test_quota_isolated_per_instance(monkeypatch):
    monkeypatch.setattr(docker_exec, "_active_sessions", {})
    _acquire_slot("i1", max_sessions=1)
    # 其他实例不受影响
    _acquire_slot("i2", max_sessions=1)
    with pytest.raises(TerminalQuotaExceeded):
        _acquire_slot("i1", max_sessions=1)
    _release_slot("i1")
    _release_slot("i2")


# ── adapter 工厂 ─────────────────────────────────────────

def test_get_terminal_adapter_docker():
    inst = _make_instance(compute_provider="docker")
    adapter = get_terminal_adapter(inst)
    assert isinstance(adapter, DockerTerminalAdapter)
    assert adapter.supports(inst) is True
    assert is_terminal_supported(inst) is True


def test_get_terminal_adapter_k8s_unsupported():
    inst = _make_instance(compute_provider="k8s")
    adapter = get_terminal_adapter(inst)
    assert isinstance(adapter, K8sTerminalAdapter)
    # K8s 预留扩展点，当前不支持
    assert adapter.supports(inst) is False
    assert is_terminal_supported(inst) is False


def test_get_terminal_adapter_unknown_provider():
    inst = _make_instance(compute_provider="process")
    assert get_terminal_adapter(inst) is None
    assert is_terminal_supported(inst) is False


# ── InstanceInfo.terminal_supported 派生字段 ───────────────

def _base_info_payload(**overrides):
    payload = {
        "id": "inst-1",
        "name": "demo",
        "slug": "demo",
        "cluster_id": "cls-1",
        "namespace": "default",
        "image_version": "v1",
        "replicas": 1,
        "status": "running",
        "service_type": "ClusterIP",
        "compute_provider": "docker",
        "runtime": "openclaw",
        "created_by": "u-1",
        "created_at": "2025-01-01T00:00:00",
        "updated_at": "2025-01-01T00:00:00",
    }
    payload.update(overrides)
    return payload


def test_instance_info_terminal_supported_docker():
    info = InstanceInfo(**_base_info_payload(compute_provider="docker"))
    assert info.terminal_supported is True


def test_instance_info_terminal_supported_k8s():
    info = InstanceInfo(**_base_info_payload(compute_provider="k8s"))
    assert info.terminal_supported is False
