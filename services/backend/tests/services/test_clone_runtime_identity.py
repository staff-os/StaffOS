"""克隆恢复后的运行时身份重置 — backup_service._reset_cloned_runtime_identity。

备份恢复是整包解压覆盖，源实例配置里的渠道凭证、平台通道 account（apiToken /
instanceId）和指向 LLM Proxy 的 wp_api_key 会原样落到副本上。这里覆盖重置的编排：
渠道被剥离并写回、OpenClaw 的平台通道按副本身份重建、LLM 配置以副本自己的
wp_api_key 重写，且重写阶段不重启（重启由调用方在最后统一做一次）。
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest

from app.services import backup_service


class _FakeFS:
    """够用的 RemoteFS 替身：记录最后写入的配置。"""

    def __init__(self, initial: dict | None):
        self.initial = initial
        self.written: dict | None = None


def _patch_remote_fs(monkeypatch, fs: _FakeFS):
    @contextlib.asynccontextmanager
    async def _fake_remote_fs(instance, db):
        yield fs

    monkeypatch.setattr(
        "app.services.nfs_mount.remote_fs", _fake_remote_fs, raising=True,
    )


def _patch_adapter(monkeypatch, fs: _FakeFS, runtime: str):
    """让 adapter 的 read/write 走 _FakeFS，其余保持真实实现。

    ``merge_channels`` 与 ``strip_tunnel_identity`` 都用真的：这两步「剥掉了什么」
    正是本文件要验的，替成假的等于什么都没测。
    """
    from app.services.runtime import config_adapter as ca

    real = ca.get_config_adapter(runtime)

    async def _read(_fs):
        return fs.initial

    async def _write(_fs, data):
        fs.written = data

    adapter = SimpleNamespace(
        read_config=_read,
        write_config=_write,
        merge_channels=real.merge_channels,
        strip_tunnel_identity=real.strip_tunnel_identity,
    )
    monkeypatch.setattr(
        ca, "get_config_adapter", lambda _rt, _agent_key=None: adapter, raising=True,
    )


def _instance(runtime: str) -> SimpleNamespace:
    return SimpleNamespace(id="clone-1", runtime=runtime, name="副本")


@pytest.mark.asyncio
async def test_reset_strips_channels_and_rewrites_llm_config(monkeypatch):
    """qwenpaw：第三方渠道凭证被剥离，LLM 配置重写且不在此步重启。"""
    fs = _FakeFS({
        "channels": {
            "feishu": {"app_secret": "SOURCE-SECRET"},
            # 共享宿主里客居实例的隧道身份写在 agent.json 的 staffos 通道里，
            # 整包解压会把源实例的 instance_id / token 一起带过来
            "staffos": {
                "enabled": True,
                "instance_id": "src-inst",
                "token": "SRC-TOKEN",
                "api_url": "http://src/api",
                "tunnel_url": "ws://src/tunnel",
            },
        },
    })
    _patch_remote_fs(monkeypatch, fs)
    _patch_adapter(monkeypatch, fs, "qwenpaw")

    order: list = []

    async def _fake_purge(instance, db):
        order.append("purge")

    async def _fake_sync(instance, db, *, restart_runtime_after_write=True):
        order.append(("sync", instance.id, restart_runtime_after_write))

    monkeypatch.setattr(
        "app.services.llm_config_service.purge_inherited_llm_credentials",
        _fake_purge, raising=True,
    )
    monkeypatch.setattr(
        "app.services.llm_config_service.sync_runtime_llm_config",
        _fake_sync, raising=True,
    )

    await backup_service._reset_cloned_runtime_identity(_instance("qwenpaw"), db=None)

    assert fs.written is not None, "剥离后的配置必须写回"
    assert "feishu" not in fs.written["channels"], "源实例渠道凭证不能留在副本上"
    # 平台自用通道保留以免副本失联，但身份必须被清空 —— 留着的话副本一起来
    # 就用源实例的 instance_id 连隧道，把源实例顶下线
    assert fs.written["channels"].get("staffos") == {"enabled": True}
    # 清必须在写之前：sync 在无 provider 配置时会提前返回、不覆盖，
    # 顺序反了源实例的 apiKey 就留下来了
    assert order == ["purge", ("sync", "clone-1", False)]


@pytest.mark.asyncio
async def test_reset_rebuilds_platform_channel_for_openclaw(monkeypatch):
    """OpenClaw 的网关令牌与 instanceId 落在配置文件里，须按副本身份重建。"""
    fs = _FakeFS({
        "channels": {
            "dingtalk": {"accounts": {"default": {"appSecret": "SOURCE-SECRET"}}},
            "staffos": {
                "accounts": {
                    "default": {"instanceId": "src-inst", "apiToken": "SRC-TOKEN"},
                },
            },
        },
        "gateway": {"auth": {"token": "SRC-TOKEN"}},
    })
    _patch_remote_fs(monkeypatch, fs)
    _patch_adapter(monkeypatch, fs, "openclaw")

    ensure_calls: list[str] = []

    async def _fake_ensure(instance, db):
        ensure_calls.append(instance.id)

    async def _fake_sync(instance, db, *, restart_runtime_after_write=True):
        pass

    async def _fake_purge(instance, db):
        pass

    monkeypatch.setattr(
        "app.services.llm_config_service.ensure_staffos_channel_plugin",
        _fake_ensure, raising=True,
    )
    monkeypatch.setattr(
        "app.services.llm_config_service.purge_inherited_llm_credentials",
        _fake_purge, raising=True,
    )
    monkeypatch.setattr(
        "app.services.llm_config_service.sync_runtime_llm_config",
        _fake_sync, raising=True,
    )

    await backup_service._reset_cloned_runtime_identity(_instance("openclaw"), db=None)

    assert "dingtalk" not in fs.written["channels"]
    # 源实例的 account 必须先清掉：ensure_* 用 setdefault 注入 default，
    # 留着的话副本会继续拿源实例的 apiToken / instanceId 回连后端
    assert "staffos" not in fs.written["channels"]
    assert ensure_calls == ["clone-1"], "须按副本身份重建平台通道与网关令牌"


@pytest.mark.asyncio
async def test_reset_skips_unknown_runtime(monkeypatch):
    """未知 runtime 没有配置适配器时跳过，不应炸掉克隆流程。"""
    def _raise(_rt, _agent_key=None):
        raise ValueError("不支持的 runtime")

    monkeypatch.setattr(
        "app.services.runtime.config_adapter.get_config_adapter",
        _raise, raising=True,
    )

    called = False

    async def _fake_sync(instance, db, *, restart_runtime_after_write=True):
        nonlocal called
        called = True

    monkeypatch.setattr(
        "app.services.llm_config_service.sync_runtime_llm_config",
        _fake_sync, raising=True,
    )

    await backup_service._reset_cloned_runtime_identity(_instance("zeroclaw"), db=None)

    assert called is False


@pytest.mark.asyncio
async def test_reset_survives_config_read_failure(monkeypatch):
    """配置读写失败只记日志：副本已经部署出来了，不该整单判失败。"""
    from app.services.runtime import config_adapter as ca

    async def _boom(_fs):
        raise ValueError("config.json 格式无法解析")

    fs = _FakeFS(None)
    _patch_remote_fs(monkeypatch, fs)
    adapter = SimpleNamespace(
        read_config=_boom,
        write_config=None,
        merge_channels=None,
    )
    monkeypatch.setattr(
        ca, "get_config_adapter", lambda _rt, _agent_key=None: adapter, raising=True,
    )

    sync_calls: list[str] = []

    async def _fake_sync(instance, db, *, restart_runtime_after_write=True):
        sync_calls.append(instance.id)

    async def _fake_purge(instance, db):
        pass

    monkeypatch.setattr(
        "app.services.llm_config_service.purge_inherited_llm_credentials",
        _fake_purge, raising=True,
    )
    monkeypatch.setattr(
        "app.services.llm_config_service.sync_runtime_llm_config",
        _fake_sync, raising=True,
    )

    await backup_service._reset_cloned_runtime_identity(_instance("qwenpaw"), db=None)

    # 渠道剥离失败不阻断后续的 LLM 配置重写
    assert sync_calls == ["clone-1"]
