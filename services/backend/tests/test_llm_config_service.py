from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.services import llm_config_service


def test_staffos_tool_names_are_complete() -> None:
    """锁住写进 openclaw.json tools.allow 的工具名。

    这些名字来自引擎侧注册点（plugins/channel-staffos/src/tools.ts、
    openclaw.plugin.json 的 contracts.tools），并与已安装实例保持兼容。
    改名要先在引擎侧改完并铺到存量实例，后端单方面改会直接失配。
    """
    assert llm_config_service.STAFFOS_TOOL_NAMES == (
        "staffos_blackboard",
        "staffos_topology",
        "staffos_performance",
        "staffos_proposals",
        "staffos_gene_discovery",
        "staffos_file_download",
        "staffos_chat_history",
        "staffos_shared_files",
        "staffos_knowledge",
        "staffos_recruit",
        "web_fetch",
        "exec",
    )


async def test_build_hermes_provider_payload_uses_named_custom_provider(monkeypatch) -> None:
    configs = [
        SimpleNamespace(
            provider="test-openai",
            key_source="org",
            selected_models=[{"id": "gpt-4.1", "name": "GPT-4.1"}],
            base_url="https://llm.example.com/v1",
            api_type="openai-completions",
        )
    ]
    org_keys = {
        "test-openai": SimpleNamespace(
            provider="test-openai",
            api_key="secret-key",
            base_url="https://llm.example.com/v1",
            api_type="openai-completions",
        )
    }

    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_INTERNAL_URL", "http://llm-proxy.internal:4100")
    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_URL", "https://llm-proxy.example.com")
    providers, env_updates, primary = await llm_config_service._build_hermes_provider_payload(
        configs,
        wp_api_key="wp-token",
        user_keys={},
        org_keys=org_keys,
        use_external_proxy=False,
    )

    assert providers == [{
        "name": "staffos-test-openai",
        "base_url": "http://llm-proxy.internal:4100/test-openai/v1",
        "key_env": "STAFFOS_WP_API_KEY",
        "api_mode": "chat_completions",
        "model": "gpt-4.1",
    }]
    assert env_updates == {"STAFFOS_WP_API_KEY": "wp-token"}
    assert primary == {
        "provider": "custom:staffos-test-openai",
        "base_url": "http://llm-proxy.internal:4100/test-openai/v1",
        "model": "gpt-4.1",
    }


async def test_build_hermes_provider_payload_rewrites_docker_org_custom_provider(monkeypatch) -> None:
    configs = [
        SimpleNamespace(
            provider="glm",
            key_source="org",
            selected_models=[{"id": "glm-5-turbo", "name": "glm-5-turbo"}],
            base_url="https://open.bigmodel.cn/api/coding/paas/v4",
            api_type="openai-completions",
        )
    ]
    org_keys = {
        "glm": SimpleNamespace(
            provider="glm",
            api_key="org-secret",
            base_url="https://open.bigmodel.cn/api/coding/paas/v4",
            api_type="openai-completions",
        )
    }

    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_INTERNAL_URL", "http://llm-proxy:8080")
    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_URL", "http://localhost:4511")

    providers, env_updates, primary = await llm_config_service._build_hermes_provider_payload(
        configs,
        wp_api_key="wp-token",
        user_keys={},
        org_keys=org_keys,
        use_external_proxy=False,
        compute_provider="docker",
    )

    assert providers == [{
        "name": "staffos-glm",
        "base_url": "http://host.docker.internal:4511/glm/v1",
        "key_env": "STAFFOS_WP_API_KEY",
        "api_mode": "chat_completions",
        "model": "glm-5-turbo",
    }]
    assert env_updates == {"STAFFOS_WP_API_KEY": "wp-token"}
    assert primary == {
        "provider": "custom:staffos-glm",
        "base_url": "http://host.docker.internal:4511/glm/v1",
        "model": "glm-5-turbo",
    }


async def test_build_hermes_provider_payload_routes_personal_provider_through_proxy(
    monkeypatch,
) -> None:
    """个人 Key 与全站 Key 一样经 LLM Proxy 转发，调用量才记得到账上。"""
    configs = [
        SimpleNamespace(
            provider="personal-openai",
            key_source="personal",
            selected_models=[{"id": "gpt-4.1-mini", "name": "GPT-4.1 mini"}],
            base_url="https://personal.example.com/v1",
            api_type="openai-completions",
        )
    ]
    user_keys = {
        "personal-openai": SimpleNamespace(
            provider="personal-openai",
            api_key="personal-secret",
            base_url="https://personal.example.com/v1",
            api_type="openai-completions",
        )
    }

    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_INTERNAL_URL", "http://llm-proxy.internal:4100")
    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_URL", "https://llm-proxy.example.com")

    providers, env_updates, primary = await llm_config_service._build_hermes_provider_payload(
        configs,
        wp_api_key="wp-token",
        user_keys=user_keys,
        org_keys={},
        use_external_proxy=False,
    )

    assert providers == [{
        "name": "staffos-personal-openai",
        "base_url": "http://llm-proxy.internal:4100/personal-openai/v1",
        "key_env": "STAFFOS_WP_API_KEY",
        "api_mode": "chat_completions",
        "model": "gpt-4.1-mini",
    }]
    assert env_updates == {"STAFFOS_WP_API_KEY": "wp-token"}
    assert primary == {
        "provider": "custom:staffos-personal-openai",
        "base_url": "http://llm-proxy.internal:4100/personal-openai/v1",
        "model": "gpt-4.1-mini",
    }


async def test_build_hermes_provider_payload_rewrites_docker_personal_provider(monkeypatch) -> None:
    configs = [
        SimpleNamespace(
            provider="personal-openai",
            key_source="personal",
            selected_models=[{"id": "gpt-4.1-mini", "name": "GPT-4.1 mini"}],
            base_url="https://personal.example.com/v1",
            api_type="openai-completions",
        )
    ]
    user_keys = {
        "personal-openai": SimpleNamespace(
            provider="personal-openai",
            api_key="personal-secret",
            base_url="https://personal.example.com/v1",
            api_type="openai-completions",
        )
    }

    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_INTERNAL_URL", "http://llm-proxy:8080")
    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_URL", "http://localhost:4511")

    providers, env_updates, primary = await llm_config_service._build_hermes_provider_payload(
        configs,
        wp_api_key="wp-token",
        user_keys=user_keys,
        org_keys={},
        use_external_proxy=False,
        compute_provider="docker",
    )

    assert providers == [{
        "name": "staffos-personal-openai",
        "base_url": "http://host.docker.internal:4511/personal-openai/v1",
        "key_env": "STAFFOS_WP_API_KEY",
        "api_mode": "chat_completions",
        "model": "gpt-4.1-mini",
    }]
    assert env_updates == {"STAFFOS_WP_API_KEY": "wp-token"}
    assert primary == {
        "provider": "custom:staffos-personal-openai",
        "base_url": "http://host.docker.internal:4511/personal-openai/v1",
        "model": "gpt-4.1-mini",
    }


async def test_build_hermes_provider_payload_uses_org_gemini_allowed_model(monkeypatch) -> None:
    configs = [
        SimpleNamespace(
            provider="gemini",
            key_source="org",
            selected_models=None,
            base_url=None,
            api_type=None,
        )
    ]
    org_keys = {
        "gemini": SimpleNamespace(
            provider="gemini",
            api_key="org-real-key",
            base_url="https://generativelanguage.googleapis.com",
            api_type="google-generative-ai",
            allowed_models=["gemini-2.5-flash"],
        )
    }

    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_INTERNAL_URL", "http://llm-proxy.internal:4100")
    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_URL", "https://llm-proxy.example.com")

    providers, env_updates, primary = await llm_config_service._build_hermes_provider_payload(
        configs,
        wp_api_key="wp-token",
        user_keys={},
        org_keys=org_keys,
        use_external_proxy=False,
    )

    assert providers == [{
        "name": "staffos-gemini",
        "base_url": "http://llm-proxy.internal:4100/gemini",
        "key_env": "STAFFOS_WP_API_KEY",
        "api_mode": "chat_completions",
        "model": "gemini-2.5-flash",
    }]
    assert env_updates == {"STAFFOS_WP_API_KEY": "wp-token"}
    assert primary == {
        "provider": "custom:staffos-gemini",
        "base_url": "http://llm-proxy.internal:4100/gemini",
        "model": "gemini-2.5-flash",
    }


async def test_build_hermes_provider_payload_rewrites_docker_gemini_without_v1(monkeypatch) -> None:
    configs = [
        SimpleNamespace(
            provider="gemini",
            key_source="org",
            selected_models=None,
            base_url=None,
            api_type=None,
        )
    ]
    org_keys = {
        "gemini": SimpleNamespace(
            provider="gemini",
            api_key="org-real-key",
            base_url="https://generativelanguage.googleapis.com",
            api_type="google-generative-ai",
            allowed_models=["gemini-2.5-flash"],
        )
    }

    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_INTERNAL_URL", "http://llm-proxy:8080")
    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_URL", "http://localhost:4511")

    providers, env_updates, primary = await llm_config_service._build_hermes_provider_payload(
        configs,
        wp_api_key="wp-token",
        user_keys={},
        org_keys=org_keys,
        use_external_proxy=False,
        compute_provider="docker",
    )

    assert providers == [{
        "name": "staffos-gemini",
        "base_url": "http://host.docker.internal:4511/gemini",
        "key_env": "STAFFOS_WP_API_KEY",
        "api_mode": "chat_completions",
        "model": "gemini-2.5-flash",
    }]
    assert env_updates == {"STAFFOS_WP_API_KEY": "wp-token"}
    assert primary == {
        "provider": "custom:staffos-gemini",
        "base_url": "http://host.docker.internal:4511/gemini",
        "model": "gemini-2.5-flash",
    }


async def test_build_hermes_provider_payload_routes_personal_gemini_via_proxy(monkeypatch) -> None:
    configs = [
        SimpleNamespace(
            provider="gemini",
            key_source="personal",
            selected_models=[{"id": "gemini-2.5-pro", "name": "Gemini 2.5 Pro"}],
            base_url=None,
            api_type=None,
        )
    ]
    user_keys = {
        "gemini": SimpleNamespace(
            provider="gemini",
            api_key="personal-real-key",
            base_url="https://generativelanguage.googleapis.com",
            api_type="google-generative-ai",
        )
    }

    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_INTERNAL_URL", "http://llm-proxy.internal:4100")
    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_URL", "https://llm-proxy.example.com")

    providers, env_updates, primary = await llm_config_service._build_hermes_provider_payload(
        configs,
        wp_api_key="wp-token",
        user_keys=user_keys,
        org_keys={},
        use_external_proxy=False,
    )

    assert providers == [{
        "name": "staffos-gemini",
        "base_url": "http://llm-proxy.internal:4100/gemini",
        "key_env": "STAFFOS_WP_API_KEY",
        "api_mode": "chat_completions",
        "model": "gemini-2.5-pro",
    }]
    assert env_updates == {"STAFFOS_WP_API_KEY": "wp-token"}
    assert "personal-real-key" not in env_updates.values()
    assert primary == {
        "provider": "custom:staffos-gemini",
        "base_url": "http://llm-proxy.internal:4100/gemini",
        "model": "gemini-2.5-pro",
    }


def test_dotenv_roundtrip_preserves_values() -> None:
    raw = 'OPENAI_API_KEY="abc123"\nOTHER=value\n'

    parsed = llm_config_service._parse_dotenv(raw)

    assert parsed == {"OPENAI_API_KEY": "abc123", "OTHER": "value"}
    assert llm_config_service._dump_dotenv(parsed) == 'OPENAI_API_KEY="abc123"\nOTHER="value"\n'


async def test_restart_runtime_recovers_hermes_pending_without_openclaw_force(monkeypatch) -> None:
    instance = SimpleNamespace(
        runtime="hermes",
        compute_provider="k8s",
        namespace="ns-hermes",
        slug="hermes-1",
        name="Hermes",
        llm_config_pending=True,
    )
    db = AsyncMock()
    k8s = SimpleNamespace(
        restart_deployment=AsyncMock(),
        set_deployment_env=AsyncMock(),
        remove_deployment_env=AsyncMock(),
    )
    sync_hermes = AsyncMock()
    sync_openclaw = AsyncMock()

    monkeypatch.setattr(llm_config_service, "_get_k8s_client", AsyncMock(return_value=k8s))
    monkeypatch.setattr(llm_config_service, "_poll_pod_ready", AsyncMock(return_value=True))
    monkeypatch.setattr(llm_config_service, "sync_hermes_llm_config", sync_hermes)
    monkeypatch.setattr(llm_config_service, "sync_openclaw_llm_config", sync_openclaw)

    result = await llm_config_service.restart_runtime(instance, db)

    assert result == {"status": "ok", "message": "配置已恢复并重启完成"}
    sync_hermes.assert_awaited_once_with(
        instance,
        db,
        restart_runtime_after_write=False,
    )
    sync_openclaw.assert_not_awaited()
    assert k8s.restart_deployment.await_count == 2
    k8s.restart_deployment.assert_any_await("ns-hermes", "hermes-1")
    k8s.set_deployment_env.assert_not_awaited()
    k8s.remove_deployment_env.assert_not_awaited()
    assert instance.llm_config_pending is False
    db.commit.assert_awaited_once()


async def test_ensure_channel_plugin_restores_workspace_accounts(monkeypatch) -> None:
    """回归：ensure_staffos_channel_plugin 在重新部署 / 启动同步整体重写
    openclaw.json 时，必须依据 DB 中的 WorkspaceAgent 重建已加入办公室的 account
    条目。否则 default account 的 workspaceId 为空，channel plugin isConfigured
    判定为 false，openclaw 不启动 tunnel，AI 员工永久离线。
    """
    from pathlib import Path

    instance = SimpleNamespace(
        id="inst-1",
        name="test-agent",
        runtime="openclaw",
        compute_provider="k8s",
        env_vars='{"GATEWAY_TOKEN": "tok-123"}',
        proxy_token="proxy-tok",
    )

    written: dict = {}

    class _FakeRemoteFS:
        async def __aenter__(self):
            return SimpleNamespace()

        async def __aexit__(self, *exc):
            return False

    async def _capture(_fs, config):
        written.clear()
        written.update(config)

    monkeypatch.setattr(
        llm_config_service.settings, "AGENT_API_BASE_URL",
        "https://api.example.com/api/v1",
    )
    monkeypatch.setattr(llm_config_service.settings, "TUNNEL_BASE_URL", "")
    monkeypatch.setattr(
        llm_config_service, "_get_plugin_source_dir", lambda: Path("/tmp/plugin"),
    )
    monkeypatch.setattr(
        llm_config_service, "remote_fs", lambda *a, **k: _FakeRemoteFS(),
    )
    monkeypatch.setattr(llm_config_service, "_deploy_plugin_files", AsyncMock())
    monkeypatch.setattr(
        llm_config_service, "_read_config_file", AsyncMock(return_value={}),
    )
    monkeypatch.setattr(
        llm_config_service, "_write_config_file", AsyncMock(side_effect=_capture),
    )

    db = AsyncMock()
    db.execute.return_value = SimpleNamespace(all=lambda: [("ws-A",), ("ws-B",)])

    await llm_config_service.ensure_staffos_channel_plugin(instance, db)

    accounts = written["channels"]["staffos"]["accounts"]
    assert set(accounts) == {"default", "ws-A", "ws-B"}
    assert accounts["ws-A"]["workspaceId"] == "ws-A"
    assert accounts["ws-B"]["workspaceId"] == "ws-B"
    # default 必须指向真实办公室（非空 workspaceId），channel plugin 才会启动 tunnel
    assert accounts["default"]["workspaceId"] in {"ws-A", "ws-B"}
    assert accounts["default"]["apiToken"] == "tok-123"


def test_build_providers_config_moves_default_to_front(monkeypatch) -> None:
    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_INTERNAL_URL", "http://llm-proxy:8080")
    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_URL", "http://llm-proxy:8080")
    configs = [
        SimpleNamespace(provider="alpha-openai", key_source="org", selected_models=[{"id": "a-1"}], base_url=None, api_type=None, is_default=False),
        SimpleNamespace(provider="zeta-openai", key_source="org", selected_models=[{"id": "z-1"}], base_url=None, api_type=None, is_default=True),
    ]
    providers = llm_config_service._build_providers_config(configs, "wp", {}, org_keys={})
    assert list(providers.keys())[0] == "zeta-openai"

    config: dict = {}
    llm_config_service._set_default_agent_model(config, providers)
    assert config["agents"]["defaults"]["model"]["primary"] == "zeta-openai/z-1"


def test_build_providers_config_keeps_order_without_default(monkeypatch) -> None:
    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_INTERNAL_URL", "http://llm-proxy:8080")
    monkeypatch.setattr(llm_config_service.settings, "LLM_PROXY_URL", "http://llm-proxy:8080")
    configs = [
        SimpleNamespace(provider="alpha-openai", key_source="org", selected_models=[{"id": "a-1"}], base_url=None, api_type=None, is_default=False),
        SimpleNamespace(provider="zeta-openai", key_source="org", selected_models=[{"id": "z-1"}], base_url=None, api_type=None, is_default=False),
    ]
    providers = llm_config_service._build_providers_config(configs, "wp", {}, org_keys={})
    assert list(providers.keys()) == ["alpha-openai", "zeta-openai"]


def test_llm_schemas_is_default_field() -> None:
    from app.schemas.llm import (
        InstanceProviderConfigEntry,
        InstanceProviderConfigItem,
        LlmConfigItem,
    )
    assert LlmConfigItem(provider="x").is_default is False
    assert InstanceProviderConfigItem(provider="x", key_source="org").is_default is False
    assert InstanceProviderConfigEntry(provider="x", key_source="org").is_default is False
    assert InstanceProviderConfigItem(provider="x", key_source="org", is_default=True).is_default is True


class _FakeFS:
    """只实现 qwenpaw_llm_config_present 用到的两个读操作。"""

    def __init__(self, files: dict[str, str]):
        self._files = files

    async def read_text(self, path: str) -> str | None:
        return self._files.get(path)

    async def exists(self, path: str) -> bool:
        return path in self._files


def _patch_remote_fs(monkeypatch, fs) -> None:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _fake_remote_fs(instance, db):
        yield fs

    monkeypatch.setattr(llm_config_service, "remote_fs", _fake_remote_fs)


def _qwenpaw_host() -> SimpleNamespace:
    return SimpleNamespace(runtime="qwenpaw", slug="builtin-host-1", name="内置智能体宿主")


async def test_qwenpaw_llm_config_present_true_when_complete(monkeypatch) -> None:
    root = llm_config_service.QWENPAW_PROVIDERS_ROOT_REL
    fs = _FakeFS({
        llm_config_service.QWENPAW_MANAGED_MANIFEST_REL: '{"provider_ids": ["staffos-vllm"]}',
        f"{root}/custom/staffos-vllm.json": "{}",
        f"{root}/active_model.json": "{}",
    })
    _patch_remote_fs(monkeypatch, fs)

    assert await llm_config_service.qwenpaw_llm_config_present(_qwenpaw_host(), AsyncMock()) is True


async def test_qwenpaw_llm_config_present_false_when_dir_wiped(monkeypatch) -> None:
    """宿主换容器 / 数据目录重建后 .secret/providers 是空的。

    这正是内置智能体集体报「运行失败：Internal error」的成因：引擎挑不出模型，
    在 runtime/builder.py 抛 No active model configured，渠道基类统一改写成
    Internal error 发回平台。
    """
    _patch_remote_fs(monkeypatch, _FakeFS({}))

    assert await llm_config_service.qwenpaw_llm_config_present(_qwenpaw_host(), AsyncMock()) is False


async def test_qwenpaw_llm_config_present_false_when_active_model_missing(monkeypatch) -> None:
    root = llm_config_service.QWENPAW_PROVIDERS_ROOT_REL
    fs = _FakeFS({
        llm_config_service.QWENPAW_MANAGED_MANIFEST_REL: '{"provider_ids": ["staffos-vllm"]}',
        f"{root}/custom/staffos-vllm.json": "{}",
    })
    _patch_remote_fs(monkeypatch, fs)

    assert await llm_config_service.qwenpaw_llm_config_present(_qwenpaw_host(), AsyncMock()) is False


async def test_qwenpaw_llm_config_present_false_when_provider_file_missing(monkeypatch) -> None:
    """清单在、provider 文件没了：引擎 glob 不到就等于没有这个 provider。"""
    root = llm_config_service.QWENPAW_PROVIDERS_ROOT_REL
    fs = _FakeFS({
        llm_config_service.QWENPAW_MANAGED_MANIFEST_REL: '{"provider_ids": ["staffos-vllm"]}',
        f"{root}/active_model.json": "{}",
    })
    _patch_remote_fs(monkeypatch, fs)

    assert await llm_config_service.qwenpaw_llm_config_present(_qwenpaw_host(), AsyncMock()) is False


async def test_qwenpaw_llm_config_present_true_when_unreachable(monkeypatch) -> None:
    """探不到容器不等于配置缺失，否则实例一离线就会被反复重下发 + 重启。"""
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _boom(instance, db):
        raise RuntimeError("docker unavailable")
        yield  # pragma: no cover

    monkeypatch.setattr(llm_config_service, "remote_fs", _boom)

    assert await llm_config_service.qwenpaw_llm_config_present(_qwenpaw_host(), AsyncMock()) is True


async def test_qwenpaw_llm_config_present_skips_other_runtimes(monkeypatch) -> None:
    _patch_remote_fs(monkeypatch, _FakeFS({}))
    other = SimpleNamespace(runtime="openclaw", slug="x", name="x")

    assert await llm_config_service.qwenpaw_llm_config_present(other, AsyncMock()) is True


class _RecordingFS(_FakeFS):
    """在 _FakeFS 基础上补齐写入侧，够 _write_qwenpaw_runtime_config 跑通。"""

    def __init__(self, files: dict[str, str] | None = None):
        super().__init__(dict(files or {}))
        self.removed: list[str] = []
        #: 每个路径写入时用的权限位。provider 文件带明文 api_key，必须是 0600。
        self.modes: dict[str, int | None] = {}

    async def write_text(
        self, path: str, content: str, *, mode: int | None = None,
    ) -> None:
        # 签名跟着真 RemoteFS 走：少一个关键字参数，这个替身就会在调用方开始传
        # mode 的那天变成一个假的 TypeError，而不是测出真问题
        self._files[path] = content
        self.modes[path] = mode

    async def remove(self, path: str) -> None:
        self.removed.append(path)
        self._files.pop(path, None)

    async def list_dir(self, path: str):
        return []

    @property
    def files(self) -> dict[str, str]:
        return self._files


async def test_qwenpaw_write_skips_restart_for_service_managed_host(monkeypatch) -> None:
    """按服务对待的宿主写完配置不去 docker restart。

    容器归 docker compose，后端没权也没有正确的容器名（``docker restart
    builtin-host-1`` 找不到 compose 起的那个容器）。硬发一次只会留下一条
    「重启失败」的误导性 warning，真正该告诉运维的是「去执行 compose restart」。
    """
    from app.services import shared_host

    instance = SimpleNamespace(
        runtime="qwenpaw",
        slug="builtin-host-1",
        name="内置智能体宿主",
        compute_provider="docker",
        host_instance_id=None,
        llm_config_pending=True,
    )
    fs = _RecordingFS()
    _patch_remote_fs(monkeypatch, fs)
    monkeypatch.setattr(shared_host, "is_service_managed", lambda slug: slug == "builtin-host-1")
    monkeypatch.setattr(
        llm_config_service,
        "_build_qwenpaw_provider_payload",
        AsyncMock(return_value=(
            [{"id": "staffos-vllm"}],
            {"provider_id": "staffos-vllm", "model": "qwen3"},
        )),
    )
    restart = AsyncMock()
    monkeypatch.setattr(
        llm_config_service, "get_config_adapter",
        lambda runtime: SimpleNamespace(restart=restart),
    )
    db = AsyncMock()

    await llm_config_service._write_qwenpaw_runtime_config(
        instance, db, [SimpleNamespace(provider="vllm")],
        wp_api_key="wp",
        user_keys={},
        org_keys={},
        use_external_proxy=False,
        restart_runtime_after_write=True,
    )

    root = llm_config_service.QWENPAW_PROVIDERS_ROOT_REL
    assert f"{root}/custom/staffos-vllm.json" in fs.files
    assert f"{root}/active_model.json" in fs.files
    assert llm_config_service.QWENPAW_MANAGED_MANIFEST_REL in fs.files
    restart.assert_not_awaited()
    assert instance.llm_config_pending is False


async def test_qwenpaw_write_restarts_self_built_host(monkeypatch) -> None:
    """后端自建的容器仍旧写完就重启——不重启 ProviderManager 不会重读凭证。"""
    from app.services import shared_host

    instance = SimpleNamespace(
        runtime="qwenpaw",
        slug="agent-abc",
        name="某个 AI 员工",
        compute_provider="docker",
        host_instance_id=None,
        llm_config_pending=False,
    )
    fs = _RecordingFS()
    _patch_remote_fs(monkeypatch, fs)
    monkeypatch.setattr(shared_host, "is_service_managed", lambda slug: False)
    monkeypatch.setattr(
        llm_config_service,
        "_build_qwenpaw_provider_payload",
        AsyncMock(return_value=(
            [{"id": "staffos-vllm"}],
            {"provider_id": "staffos-vllm", "model": "qwen3"},
        )),
    )
    restart = AsyncMock()
    monkeypatch.setattr(
        llm_config_service, "get_config_adapter",
        lambda runtime: SimpleNamespace(restart=restart),
    )

    await llm_config_service._write_qwenpaw_runtime_config(
        instance, AsyncMock(), [SimpleNamespace(provider="vllm")],
        wp_api_key="wp",
        user_keys={},
        org_keys={},
        use_external_proxy=False,
        restart_runtime_after_write=True,
    )

    restart.assert_awaited_once()
    # provider 文件里带明文 api_key，只能 0600
    assert fs.modes[
        f"{llm_config_service.QWENPAW_PROVIDERS_ROOT_REL}/custom/staffos-vllm.json"
    ] == 0o600


async def test_qwenpaw_write_skips_restart_when_live_apply_succeeds(monkeypatch) -> None:
    """热下发成功就别再重启了。

    ProviderManager 是进程级单例，重启的唯一目的就是让它重读凭证；已经经
    /api/models 推进内存之后再重启，只是白白掐断正在跑的对话。
    """
    from app.services import shared_host

    instance = SimpleNamespace(
        runtime="qwenpaw",
        slug="agent-abc",
        name="某个 AI 员工",
        compute_provider="docker",
        host_instance_id=None,
        llm_config_pending=False,
    )
    _patch_remote_fs(monkeypatch, _RecordingFS())
    monkeypatch.setattr(shared_host, "is_service_managed", lambda slug: False)
    monkeypatch.setattr(
        llm_config_service,
        "_build_qwenpaw_provider_payload",
        AsyncMock(return_value=(
            [{"id": "staffos-vllm"}],
            {"provider_id": "staffos-vllm", "model": "qwen3"},
        )),
    )
    monkeypatch.setattr(
        llm_config_service, "_apply_qwenpaw_providers_live",
        AsyncMock(return_value=True),
    )
    restart = AsyncMock()
    monkeypatch.setattr(
        llm_config_service, "get_config_adapter",
        lambda runtime: SimpleNamespace(restart=restart),
    )

    await llm_config_service._write_qwenpaw_runtime_config(
        instance, AsyncMock(), [SimpleNamespace(provider="vllm")],
        wp_api_key="wp",
        user_keys={},
        org_keys={},
        use_external_proxy=False,
        restart_runtime_after_write=True,
    )

    restart.assert_not_awaited()


async def test_apply_qwenpaw_providers_live_swallows_gateway_error(monkeypatch) -> None:
    """热下发是优化路径：失败返回 False 让调用方回落，绝不把整次同步带崩。"""
    from app.services.runtime import qwenpaw_agent_api

    monkeypatch.setattr(
        qwenpaw_agent_api, "apply_providers",
        AsyncMock(side_effect=qwenpaw_agent_api.QwenPawAgentApiError("gateway down")),
    )

    ok = await llm_config_service._apply_qwenpaw_providers_live(
        SimpleNamespace(name="某个 AI 员工"), _RecordingFS(),
        [{"id": "staffos-vllm"}], {"provider_id": "staffos-vllm", "model": "qwen3"},
        stale_ids=[],
    )

    assert ok is False
