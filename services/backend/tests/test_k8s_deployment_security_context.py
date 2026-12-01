"""Deployment 的 Pod securityContext：仅自带 user namespace 沙箱的引擎放开 seccomp。"""

from app.services.k8s import resource_builder


def _build(needs_userns_sandbox: bool):
    return resource_builder.build_deployment(
        name="demo",
        namespace="staffos",
        image="harbor.example.com/appcenter/staffos-qwenpaw:latest",
        replicas=1,
        labels={"app.kubernetes.io/name": "demo"},
        needs_userns_sandbox=needs_userns_sandbox,
    )


def test_userns_sandbox_runtime_gets_unconfined_seccomp() -> None:
    # bubblewrap 要建 user namespace，RuntimeDefault seccomp 会拦掉 clone(CLONE_NEWUSER)
    ctx = _build(True).spec.template.spec.security_context
    assert ctx is not None
    assert ctx.seccomp_profile.type == "Unconfined"


def test_default_runtime_keeps_cluster_default_seccomp() -> None:
    assert _build(False).spec.template.spec.security_context is None
