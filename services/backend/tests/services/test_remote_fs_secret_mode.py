"""密钥文件以 0600 写入 — RemoteFS.write_text 的 mode 参数。

两种实现要给出同一个结果：文件建出来就是 0600，重写一个已存在的宽权限文件
也会被收紧（创建时的 mode 对已存在的文件不起作用，这是最容易漏的一半）。
"""

from __future__ import annotations

import os
import stat

import pytest

from app.services.nfs_mount import DockerFS, PodFS, _umask_prefix


class _FakeK8s:
    def __init__(self):
        self.commands: list[list[str]] = []

    async def exec_in_pod(self, ns, pod, command, container=None):
        self.commands.append(command)
        return ""


def _mode_of(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


# ── PodFS ─────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_pod_write_sets_umask_and_chmod():
    k8s = _FakeK8s()
    fs = PodFS(k8s, "ns", "pod", "c")

    await fs.write_text(".qwenpaw/.secret/providers/custom/a.json", "{}", mode=0o600)

    write_cmd = " ".join(k8s.commands[0])
    # umask 管新建的文件，chmod 管已经存在的那个 —— 两个都要。
    assert "umask 177 &&" in write_cmd
    assert k8s.commands[-1][:2] == ["chmod", "600"]


@pytest.mark.asyncio
async def test_pod_write_without_mode_is_unchanged():
    k8s = _FakeK8s()
    fs = PodFS(k8s, "ns", "pod", "c")

    await fs.write_text("a/b.json", "{}")

    assert len(k8s.commands) == 1
    assert "umask" not in " ".join(k8s.commands[0])


def test_umask_prefix_derives_from_mode():
    assert _umask_prefix(0o600) == "umask 177 && "
    assert _umask_prefix(0o640) == "umask 137 && "
    assert _umask_prefix(None) == ""


# ── DockerFS ──────────────────────────────────────────────

@pytest.fixture()
def docker_fs(tmp_path, monkeypatch):
    from app.services import docker_constants

    monkeypatch.setattr(docker_constants, "DOCKER_DATA_DIR", tmp_path, raising=True)
    return DockerFS("slug", home_prefix=".qwenpaw")


@pytest.mark.skipif(os.name != "posix", reason="chmod 语义只在 POSIX 上成立")
@pytest.mark.asyncio
async def test_docker_write_creates_the_file_already_locked_down(docker_fs):
    rel = ".qwenpaw/.secret/providers/custom/a.json"

    await docker_fs.write_text(rel, '{"apiKey": "x"}', mode=0o600)

    p = docker_fs.host_path(rel)
    assert p.read_text(encoding="utf-8") == '{"apiKey": "x"}'
    assert _mode_of(p) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="chmod 语义只在 POSIX 上成立")
@pytest.mark.asyncio
async def test_docker_write_tightens_an_existing_wide_open_file(docker_fs):
    """升级路径：文件是老版本平台以 0644 写下的，重写时要收紧。"""
    rel = ".qwenpaw/.secret/providers/custom/a.json"
    await docker_fs.write_text(rel, "{}")
    p = docker_fs.host_path(rel)
    os.chmod(p, 0o644)

    await docker_fs.write_text(rel, '{"apiKey": "x"}', mode=0o600)

    assert _mode_of(p) == 0o600


@pytest.mark.asyncio
async def test_docker_write_without_mode_keeps_default_behaviour(docker_fs):
    await docker_fs.write_text(".qwenpaw/config.json", "{}")

    assert docker_fs.host_path(".qwenpaw/config.json").exists()
