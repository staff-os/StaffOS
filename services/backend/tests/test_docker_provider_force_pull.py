"""docker provider 的强制拉取。

这是「重新部署」在 docker 环境下真正起作用的那一步：同 tag 的镜像内容变了时，
本地那份旧的不会自动更新，`docker compose up -d` 看不出差异就是个 no-op，
容器接着跑旧镜像。先 pull 拿到新 digest，`up -d` 才会重建容器。
"""

from unittest.mock import AsyncMock

import pytest

from app.services.runtime.compute.base import InstanceComputeConfig
from app.services.runtime.compute.docker_provider import DockerComputeProvider


class _FakeProc:
    def __init__(self, returncode: int = 0, stderr: bytes = b""):
        self.returncode = returncode
        self._stderr = stderr

    async def communicate(self):
        return b"", self._stderr


@pytest.fixture
def spawned(monkeypatch, tmp_path):
    """打桩掉外部依赖，返回按顺序记录下来的 docker 子命令。"""
    calls: list[list[str]] = []

    async def fake_exec(*args, **_kwargs):
        calls.append(list(args))
        return _FakeProc()

    import app.services.runtime.compute.docker_provider as dp

    monkeypatch.setattr(dp.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(dp, "_seed_template_from_image", AsyncMock())
    monkeypatch.setattr(dp, "DOCKER_DATA_DIR", tmp_path)
    monkeypatch.setattr(dp, "_compose_path_for_slug", lambda slug: str(tmp_path / f"{slug}.yml"))
    return calls


def _config(**over) -> InstanceComputeConfig:
    return InstanceComputeConfig(
        instance_id="instance-1",
        name="agent-1",
        slug="agent-1",
        namespace="ns-1",
        image_version="v1.4.8",
        runtime="dataagent",
        env_vars={"DOCKER_HOST_PORT": "3456"},
        **over,
    )


def _subcommands(calls: list[list[str]]) -> list[str]:
    return [c[-1] for c in calls if c and c[0] == "docker"]


@pytest.mark.asyncio
async def test_force_pull_pulls_before_up(spawned) -> None:
    await DockerComputeProvider().create_instance(_config(force_pull=True))
    assert _subcommands(spawned) == ["pull", "-d"]


@pytest.mark.asyncio
async def test_default_deploy_does_not_pull(spawned) -> None:
    # 新建实例不该平白多一次 registry 往返：registry 抖一下连部署都做不成。
    await DockerComputeProvider().create_instance(_config())
    assert _subcommands(spawned) == ["-d"]


@pytest.mark.asyncio
async def test_pull_failure_reports_its_own_reason(monkeypatch, tmp_path) -> None:
    """pull 失败要能说清是拉取失败，而不是混进 `up` 的报错里。"""
    import app.services.runtime.compute.docker_provider as dp

    async def fake_exec(*args, **_kwargs):
        if args[-1] == "pull":
            return _FakeProc(1, b"Error response from daemon: manifest unknown")
        return _FakeProc()

    monkeypatch.setattr(dp.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(dp, "_seed_template_from_image", AsyncMock())
    monkeypatch.setattr(dp, "DOCKER_DATA_DIR", tmp_path)
    monkeypatch.setattr(dp, "_compose_path_for_slug", lambda slug: str(tmp_path / f"{slug}.yml"))

    with pytest.raises(RuntimeError, match="拉取镜像失败"):
        await DockerComputeProvider().create_instance(_config(force_pull=True))
