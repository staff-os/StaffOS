import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models.deploy_record import DeployStatus
from app.models.instance import InstanceStatus
from app.services import deploy_service
from app.services.deploy_service import _DeployContext


class _Result:
    def __init__(self, value):
        self.value = value

    def scalar_one(self):
        return self.value

    def scalar_one_or_none(self):
        return self.value


class _SessionFactory:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeDb:
    def __init__(self, results):
        self.results = list(results)
        self.commit = AsyncMock()

    async def execute(self, _stmt):
        return _Result(self.results.pop(0))


class _FakeK8s:
    def __init__(self):
        self.core = SimpleNamespace(
            create_namespaced_resource_quota=AsyncMock(),
            create_namespaced_config_map=AsyncMock(),
            create_namespaced_persistent_volume_claim=AsyncMock(),
            create_namespaced_secret=AsyncMock(),
            create_namespaced_service=AsyncMock(),
        )
        self.apps = SimpleNamespace(
            create_namespaced_deployment=AsyncMock(),
            patch_namespaced_deployment=AsyncMock(),
        )
        self.networking = SimpleNamespace(
            create_namespaced_ingress=AsyncMock(),
            delete_namespaced_network_policy=AsyncMock(),
            create_namespaced_network_policy=AsyncMock(),
            patch_namespaced_network_policy=AsyncMock(),
        )
        self.ensure_namespace = AsyncMock()
        self.created = []
        self.applied = []

    async def create_or_skip(self, create_fn, *args, **kwargs):
        assert callable(create_fn)
        self.created.append((create_fn, args, kwargs))

    async def apply(self, create_fn, patch_fn, namespace, name, body):
        assert callable(create_fn)
        assert callable(patch_fn)
        self.applied.append((namespace, name, body))

    async def get_deployment_status(self, namespace, name):
        return {"ready": True, "available_replicas": 1}


def _ctx(**over) -> _DeployContext:
    return _DeployContext(
        record_id="deploy-1",
        instance_id="instance-1",
        cluster_id="cluster-1",
        name="hermes-1",
        namespace="ns-hermes",
        image_version="v1",
        replicas=1,
        cpu_request="100m",
        cpu_limit="500m",
        mem_request="256Mi",
        mem_limit="1Gi",
        storage_class="fast-storage",
        storage_size="20Gi",
        quota_cpu="1",
        quota_mem="1Gi",
        env_vars={"GATEWAY_TOKEN": "token"},
        advanced_config={},
        runtime="hermes",
        pvc_access_mode="ReadWriteMany",
        **over,
    )


@pytest.mark.asyncio
async def test_execute_rebuild_pipeline_uses_current_k8s_builder_signatures(monkeypatch) -> None:
    fake_k8s = _FakeK8s()
    record = SimpleNamespace(status=DeployStatus.running, message=None, finished_at=None)
    instance = SimpleNamespace(
        status=InstanceStatus.rebuilding,
        available_replicas=0,
    )
    db = _FakeDb([
        SimpleNamespace(id="cluster-1", ingress_class="nginx"),
        record,
        instance,
    ])

    async def fake_get_config(key, _db):
        values = {
            "registry_username": "user",
            "registry_password": "pass",
            "ingress_base_domain": None,
            "ingress_subdomain_suffix": None,
            "tls_secret_name": None,
            "network_policy_ingress_enabled": "false",
            "network_policy_egress_enabled": "false",
        }
        return values.get(key)

    async def fake_resolve_image_registry(_db, _runtime):
        return "registry.example.com/staffos-hermes"

    monkeypatch.setattr(deploy_service.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(deploy_service.event_bus, "publish", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        deploy_service,
        "get_deploy_adapter",
        lambda: SimpleNamespace(
            get_namespace_labels=lambda org_id: {"staffos.io/org-id": org_id or "org-1"},
            get_tls_secret=lambda tls_secret, has_proxy: tls_secret,
            get_network_policy_org_id=lambda org_id: org_id,
            setup_proxy=AsyncMock(),
        ),
    )

    import app.core.deps as deps
    import app.services.config_service as config_service
    import app.services.registry_service as registry_service
    import app.services.runtime.registries.compute_registry as compute_registry

    monkeypatch.setattr(deps, "async_session_factory", lambda: _SessionFactory(db))
    monkeypatch.setattr(config_service, "get_config", fake_get_config)
    monkeypatch.setattr(registry_service, "resolve_image_registry", fake_resolve_image_registry)
    monkeypatch.setattr(compute_registry, "require_k8s_client", AsyncMock(return_value=fake_k8s))

    await deploy_service.execute_rebuild_pipeline(_ctx())

    fake_k8s.ensure_namespace.assert_awaited_once_with(
        "ns-hermes",
        extra_labels={"staffos.io/org-id": "org-1"},
    )

    created_by_fn = {call[0]: call[1] for call in fake_k8s.created}
    pvc = created_by_fn[fake_k8s.core.create_namespaced_persistent_volume_claim][1]
    assert pvc.metadata.name == "hermes-1-root-data"
    assert pvc.metadata.namespace == "ns-hermes"
    assert pvc.spec.storage_class_name == "fast-storage"
    assert pvc.spec.resources.requests["storage"] == "20Gi"
    assert pvc.spec.access_modes == ["ReadWriteMany"]

    deployment = fake_k8s.applied[0][2]
    assert fake_k8s.applied[0][:2] == ("ns-hermes", "hermes-1")
    assert deployment.metadata.name == "hermes-1"
    assert deployment.spec.template.spec.image_pull_secrets[0].name == "staffos-registry"
    assert record.status == DeployStatus.success
    assert instance.status == InstanceStatus.running


def _rebuild_env(monkeypatch):
    """把 execute_rebuild_pipeline 的外部依赖全打桩，返回可断言的 fake k8s。"""
    fake_k8s = _FakeK8s()
    record = SimpleNamespace(status=DeployStatus.running, message=None, finished_at=None)
    instance = SimpleNamespace(status=InstanceStatus.rebuilding, available_replicas=0)
    db = _FakeDb([
        SimpleNamespace(id="cluster-1", ingress_class="nginx"),
        record,
        instance,
    ])

    async def fake_get_config(key, _db):
        return {
            "registry_username": "user",
            "registry_password": "pass",
            "network_policy_ingress_enabled": "false",
            "network_policy_egress_enabled": "false",
        }.get(key)

    async def fake_resolve_image_registry(_db, _runtime):
        return "registry.example.com/staffos-hermes"

    monkeypatch.setattr(deploy_service.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(deploy_service.event_bus, "publish", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        deploy_service, "get_deploy_adapter",
        lambda: SimpleNamespace(
            get_namespace_labels=lambda org_id: {"staffos.io/org-id": org_id or "org-1"},
            get_tls_secret=lambda tls_secret, has_proxy: tls_secret,
            get_network_policy_org_id=lambda org_id: org_id,
            setup_proxy=AsyncMock(),
        ),
    )

    import app.core.deps as deps
    import app.services.config_service as config_service
    import app.services.registry_service as registry_service
    import app.services.runtime.registries.compute_registry as compute_registry

    monkeypatch.setattr(deps, "async_session_factory", lambda: _SessionFactory(db))
    monkeypatch.setattr(config_service, "get_config", fake_get_config)
    monkeypatch.setattr(registry_service, "resolve_image_registry", fake_resolve_image_registry)
    monkeypatch.setattr(compute_registry, "require_k8s_client", AsyncMock(return_value=fake_k8s))
    return fake_k8s


# 「重新部署」要解决的正是「tag 没变、镜像内容变了」：只改 pull policy 而 Pod
# template 一模一样的话，patch 一个相同的 spec 不会重建 Pod，等于什么都没发生。
@pytest.mark.asyncio
async def test_force_pull_sets_always_and_restart_annotation(monkeypatch) -> None:
    from app.services.k8s.resource_builder import RESTARTED_AT_ANNOTATION

    fake_k8s = _rebuild_env(monkeypatch)
    await deploy_service.execute_rebuild_pipeline(_ctx(force_pull=True))

    template = fake_k8s.applied[0][2].spec.template
    assert template.spec.containers[0].image_pull_policy == "Always"
    assert template.metadata.annotations[RESTARTED_AT_ANNOTATION]


# 常规部署路径不受影响：默认拉取策略交给 kubelet，也不该平白多出一个每次都变的
# annotation——那会让每次 patch 都触发一轮无谓的滚动重启。
@pytest.mark.asyncio
async def test_rebuild_without_force_pull_keeps_defaults(monkeypatch) -> None:
    from app.services.k8s.resource_builder import RESTARTED_AT_ANNOTATION

    fake_k8s = _rebuild_env(monkeypatch)
    await deploy_service.execute_rebuild_pipeline(_ctx())

    template = fake_k8s.applied[0][2].spec.template
    assert template.spec.containers[0].image_pull_policy is None
    assert RESTARTED_AT_ANNOTATION not in (template.metadata.annotations or {})
# 重建失败曾经把实例连同它的部署历史一起软删——用户看到的就是「智能体不见了」，
# 而容器数据其实还在盘上。只有首次部署失败才该清掉那个建到一半的实例。
@pytest.mark.asyncio
async def test_rebuild_failure_keeps_instance(monkeypatch) -> None:
    from app.models.deploy_record import DeployAction

    record = SimpleNamespace(status=None, message=None, finished_at=None)
    instance = SimpleNamespace(status=InstanceStatus.rebuilding, soft_delete=lambda: instance.__setattr__("deleted", True))
    db = _FakeDb([record, instance])
    monkeypatch.setattr(
        "app.core.deps.async_session_factory", lambda: _SessionFactory(db),
    )

    await deploy_service._mark_deploy_failed(
        _ctx(action=DeployAction.rebuild), "容器健康检查超时（240s）",
    )

    assert record.status == DeployStatus.failed
    assert instance.status == InstanceStatus.failed
    assert not hasattr(instance, "deleted")
    # 实例没被删，就不该顺手把它的部署历史也标删除
    assert db.results == []


@pytest.mark.asyncio
async def test_first_deploy_failure_still_soft_deletes(monkeypatch) -> None:
    from app.models.deploy_record import DeployAction

    record = SimpleNamespace(status=None, message=None, finished_at=None)
    deleted = []
    instance = SimpleNamespace(
        status=InstanceStatus.deploying, soft_delete=lambda: deleted.append(True),
    )
    # 首次部署失败还要把 deploy_records 一起软删，多一次 execute
    db = _FakeDb([record, instance, None])
    monkeypatch.setattr(
        "app.core.deps.async_session_factory", lambda: _SessionFactory(db),
    )

    await deploy_service._mark_deploy_failed(
        _ctx(action=DeployAction.deploy), "boom",
    )

    assert deleted == [True]
# Docker 路径的超时清理同理：重建超时时容器是用户的，多半只是起得比探测窗口慢，
# 销毁掉既断了 restart 自愈的机会，也让人没法进容器看日志。
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "destroyed"),
    [("rebuild", False), ("upgrade", False), ("deploy", True)],
)
async def test_docker_ready_timeout_destroys_only_first_deploy(
    monkeypatch, action, destroyed,
) -> None:
    from app.models.deploy_record import DeployAction
    from app.services.runtime.compute.base import ComputeHandle
    from app.services.runtime.registries import compute_registry

    handle = ComputeHandle(
        provider="docker", instance_id="instance-1", namespace="ns",
        endpoint="http://host.docker.internal:13151", status="running", extra={},
    )
    provider = SimpleNamespace(
        create_instance=AsyncMock(return_value=handle),
        destroy_instance=AsyncMock(),
    )
    monkeypatch.setattr(
        compute_registry.COMPUTE_REGISTRY, "get",
        lambda _pid: SimpleNamespace(provider=provider),
    )
    # 一直探不通，逼出超时分支；睡眠与失败落库都掐掉，只看清理动作
    monkeypatch.setattr(
        "app.services.runtime.compute.base.http_probe",
        AsyncMock(return_value={"healthy": False}),
    )
    monkeypatch.setattr(deploy_service.asyncio, "sleep", AsyncMock())
    marked = AsyncMock()
    monkeypatch.setattr(deploy_service, "_mark_deploy_failed", marked)

    # 窗口值必须来自 runtime：用一个声明了 240s 的替身引擎验证。
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY, spec_of

    slow = dataclasses.replace(
        spec_of("openclaw"), runtime_id="stub-slow-start", docker_ready_timeout_s=240,
    )
    monkeypatch.setitem(RUNTIME_REGISTRY._runtimes, "stub-slow-start", slow)

    ctx = dataclasses.replace(
        _ctx(compute_provider="docker", action=DeployAction(action)),
        runtime="stub-slow-start",
        env_vars={"DOCKER_IMAGE": "img:v1", "DOCKER_HOST_PORT": "13151"},
    )
    await deploy_service._execute_via_compute_provider(ctx)

    assert provider.destroy_instance.await_count == (1 if destroyed else 0)
    assert "240s" in marked.await_args.args[1]


def test_ready_timeout_defaults_to_60s() -> None:
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY

    assert RUNTIME_REGISTRY.get("openclaw").docker_ready_timeout_s == 60
