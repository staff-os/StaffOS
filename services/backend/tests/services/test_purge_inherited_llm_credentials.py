"""清除运行时里遗留的 LLM Provider 凭证 — llm_config_service.purge_inherited_llm_credentials。

克隆恢复是整包解压覆盖，源实例的 provider 凭证（apiKey 即源实例的 wp_api_key）会被
带到副本上。sync_* 在副本与组织都没有 provider 配置时提前返回、不覆盖，残留就留在副本
上继续以源实例身份计费。这里按 runtime 覆盖清理载体：OpenClaw 的 models.providers、
QwenPaw 托管清单指向的 provider 文件、Hermes 的 custom_providers 与 .env 密钥。
"""

from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace

import pytest
import yaml

from app.services import llm_config_service as lcs


class _FakeFS:
    def __init__(self, files: dict[str, str] | None = None):
        self.files: dict[str, str] = dict(files or {})
        self.removed: list[str] = []

    async def read_text(self, path):
        return self.files.get(str(path))

    async def write_text(self, path, content):
        self.files[str(path)] = content

    async def remove(self, path):
        self.removed.append(str(path))
        self.files.pop(str(path), None)


def _patch_fs(monkeypatch, fs: _FakeFS):
    """llm_config_service 是模块级 `from ... import remote_fs`，须打在它自身命名空间。"""

    @contextlib.asynccontextmanager
    async def _fake_remote_fs(instance, db):
        yield fs

    monkeypatch.setattr(lcs, "remote_fs", _fake_remote_fs, raising=True)


def _instance(runtime: str) -> SimpleNamespace:
    return SimpleNamespace(id="clone-1", runtime=runtime, name="副本")


@pytest.mark.asyncio
async def test_purge_openclaw_drops_providers(monkeypatch):
    key = str(lcs.OPENCLAW_CONFIG_REL)
    fs = _FakeFS({key: json.dumps({
        "models": {"providers": {"openai": {"apiKey": "staffos-wp-SOURCE"}}},
        "gateway": {"auth": {"token": "T"}},
    })})
    _patch_fs(monkeypatch, fs)

    await lcs.purge_inherited_llm_credentials(_instance("openclaw"), db=None)

    out = json.loads(fs.files[key])
    assert "providers" not in out["models"], "源实例的 provider 凭证必须清掉"
    assert out["gateway"]["auth"]["token"] == "T", "不相干的配置不该被动"


@pytest.mark.asyncio
async def test_purge_openclaw_is_noop_without_providers(monkeypatch):
    """本来就没有 providers 时不重写文件，避免无谓的 mtime 变化。"""
    key = str(lcs.OPENCLAW_CONFIG_REL)
    original = json.dumps({"gateway": {"auth": {"token": "T"}}})
    fs = _FakeFS({key: original})
    _patch_fs(monkeypatch, fs)

    await lcs.purge_inherited_llm_credentials(_instance("openclaw"), db=None)

    assert fs.files[key] == original


@pytest.mark.asyncio
async def test_purge_qwenpaw_removes_manifest_targets(monkeypatch):
    fs = _FakeFS({
        lcs.QWENPAW_MANAGED_MANIFEST_REL: json.dumps(
            {"provider_ids": ["src-a", "src-b"]},
        ),
    })
    _patch_fs(monkeypatch, fs)

    await lcs.purge_inherited_llm_credentials(_instance("qwenpaw"), db=None)

    root = lcs.QWENPAW_PROVIDERS_ROOT_REL
    assert f"{root}/custom/src-a.json" in fs.removed
    assert f"{root}/custom/src-b.json" in fs.removed
    assert f"{root}/active_model.json" in fs.removed
    assert lcs.QWENPAW_MANAGED_MANIFEST_REL in fs.removed


@pytest.mark.asyncio
async def test_purge_qwenpaw_survives_missing_manifest(monkeypatch):
    """清单缺失或损坏时不报错，仍清掉 active_model。"""
    fs = _FakeFS({lcs.QWENPAW_MANAGED_MANIFEST_REL: "{ not json"})
    _patch_fs(monkeypatch, fs)

    await lcs.purge_inherited_llm_credentials(_instance("qwenpaw"), db=None)

    assert f"{lcs.QWENPAW_PROVIDERS_ROOT_REL}/active_model.json" in fs.removed


@pytest.mark.asyncio
async def test_purge_hermes_drops_providers_and_env_keys(monkeypatch):
    cfg_key = ".hermes/config.yaml"
    env_key = str(lcs.HERMES_ENV_REL)
    fs = _FakeFS({
        cfg_key: yaml.safe_dump({
            "custom_providers": [{"name": "p", "api_key": "SOURCE"}],
            "model": {"provider": "p"},
        }),
        env_key: "STAFFOS_OPENAI_API_KEY=SOURCE\nOTHER=keep\n",
    })
    _patch_fs(monkeypatch, fs)

    await lcs.purge_inherited_llm_credentials(_instance("hermes"), db=None)

    out = yaml.safe_load(fs.files[cfg_key])
    assert "custom_providers" not in out
    assert out["model"]["provider"] == "p", "不相干的配置不该被动"
    env = lcs._parse_dotenv(fs.files[env_key])
    assert "STAFFOS_OPENAI_API_KEY" not in env
    assert env["OTHER"] == "keep", "非平台注入的环境变量必须保留"


@pytest.mark.asyncio
async def test_purge_unknown_runtime_is_noop(monkeypatch):
    fs = _FakeFS()
    _patch_fs(monkeypatch, fs)

    await lcs.purge_inherited_llm_credentials(_instance("zeroclaw"), db=None)

    assert fs.removed == []
    assert fs.files == {}
