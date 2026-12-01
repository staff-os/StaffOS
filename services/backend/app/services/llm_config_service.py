"""LLM config service: read/write openclaw.json via kubectl exec."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from urllib.parse import urlparse as _urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_staffos_webhook_base_url, settings
from app.core.exceptions import AppException, BadRequestError
from app.models.base import not_deleted
from app.models.cluster import Cluster
from app.models.instance import Instance, InstanceStatus
from app.models.instance_provider_config import InstanceProviderConfig
from app.models.org_llm_key import OrgModelProvider
from app.models.user_llm_key import UserLlmKey
from app.schemas.llm import OpenClawConfigResponse, OpenClawProviderEntry
from app.services import instance_gateway_token
from app.services.codex_provider import is_codex_provider, mask_personal_key, normalize_selected_models
from app.services.k8s.client_manager import k8s_manager
from app.services.k8s.k8s_client import K8sClient
from app.services.nfs_mount import NFSMountError, RemoteFS, remote_fs
from app.services.runtime.config_adapter import get_config_adapter
from app.utils.jsonc import ensure_exec_security, strip_jsonc

logger = logging.getLogger(__name__)

OPENCLAW_CONFIG_REL = Path(".openclaw") / "openclaw.json"
HERMES_ENV_REL = Path(".hermes") / ".env"
#: 平台写进 hermes 实例的密钥单独一份文件。
#:
#: ``.hermes/.env`` 里混着用户与引擎自己的变量，整份排出备份包会在恢复时把它们
#: 一起丢掉——这正是 ``secret_files`` 登记不了它的原因（语义是「整份文件都是密钥
#: 载体」）。拆出来之后这份文件里只有 ``STAFFOS_WP_API_KEY``，可以整份排除。
#:
#: 引擎侧靠镜像 entrypoint 在启动时把它并进进程环境：hermes 的 custom provider
#: 用 ``key_env`` 声明变量名，取值走 ``os.getenv``（镜像
#: ``site-packages/agent/auxiliary_client.py:1748``），进程环境与 ``.env`` 等价。
#: **改动次序有要求**：镜像必须先于后端上线，否则新后端写了这份文件、旧镜像不读，
#: 实例会拿不到凭证。
HERMES_STAFFOS_ENV_REL = Path(".hermes") / ".env.staffos"
HERMES_WP_API_KEY_ENV = "STAFFOS_WP_API_KEY"
# 与 qwenpaw-image entrypoint 的 QWENPAW_SECRET_DIR=${QWENPAW_WORKING_DIR}/.secret 对应
QWENPAW_PROVIDERS_ROOT_REL = ".qwenpaw/.secret/providers"
QWENPAW_MANAGED_MANIFEST_REL = f"{QWENPAW_PROVIDERS_ROOT_REL}/.staffos_managed.json"
# 仓库根 ``docker-compose.yml`` 里共享宿主的服务名。只用来拼给运维看的提示命令——
# 后端不执行 compose，写死一个名字比让它去猜部署方的文件更诚实。
_COMPOSE_SHARED_HOST_SERVICE = "shared-host"

# DataAgent 的 provider 凭证走加密存储（staffos/provider-credentials），平台从数据
# 卷直接写 provider 文件是拿不进去的——其余三个引擎那套「后端写配置文件」在这里
# 走不通。改为平台只写一份明文意图，由容器内的 bridge 调引擎自己的 /api/providers
# 落地并激活，凭证仍由引擎加密保管。契约见 bridges/dataagent/src/provisioner.ts。
DATAAGENT_PROVIDER_INTENT_REL = ".data-agent/staffos/provider.json"
# 平台托管的那条 provider 的显示名。DataAgent 的 provider id 由服务端生成、外部
# 指定不了（CreateProviderSchema 无 id 字段），bridge 只能靠这个名字认领已有记录
# 走更新。与 bridges/dataagent/src/provisioner.ts 的 MANAGED_PROVIDER_NAME 必须一致。
DATAAGENT_MANAGED_PROVIDER_NAME = "StaffOS 平台模型"

BUILTIN_PROVIDERS = {"openai", "anthropic", "gemini", "openrouter", "aliyun-bailian", "deepseek"}

PROVIDER_API_TYPE: dict[str, str] = {
    "codex": "openai-completions",
    "gemini": "google-generative-ai",
    "minimax-openai": "openai-completions",
    "minimax-anthropic": "anthropic-messages",
    "aliyun-bailian": "openai-completions",
    "deepseek": "openai-completions",
}

TRUSTED_PROXY_CIDRS = ["10.0.0.0/8", "100.64.0.0/10", "192.168.0.0/16"]
# 写进 openclaw.json 的 tools.allow。这些是**引擎侧注册的工具名**，不是平台内部
# 命名——必须与 plugins/channel-staffos/src/tools.ts 的 STAFFOS_TOOL_NAMES、
# openclaw.plugin.json 的 contracts.tools 逐字一致，对不上的名字在实例里没有对应
# 工具。工具名和种子 slug 一样是跨进程契约，engine 侧
# 的注册点（openclaw 插件 dist、hermes / qwenpaw bridge 镜像）与后端各自独立发版，
# 后端单方面改名会让存量实例直接失配。要改得先让 engine 侧全部改完并铺开。
STAFFOS_TOOL_NAMES = (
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


def _llm_spec(runtime: str | None):
    """引擎声明。放这里只为让本模块少写一行 import。"""
    from app.services.runtime.registries.runtime_registry import spec_of

    return spec_of(runtime)


def _llm_config_adapter(instance: Instance):
    """取这个实例的运行时适配器，没注册过的引擎返回 None。

    LLM 配置这条路上的分派原本是 15 处 `runtime == "xxx"`，现在全走适配器
    （P2-E-1）。不传 ``agent_key``：provider 凭证是**容器级**的，不分 agent。

    注册表里没有的 runtime 不是错误——接新引擎时它会先出现在实例上、后补适配器，
    这几条路各自跳过就好，不该把调用方炸掉。
    """
    from app.services.runtime.config_adapter import get_config_adapter as _get

    try:
        return _get(instance.runtime)
    except ValueError:
        return None


def _k8s_name(instance: Instance) -> str:
    return instance.slug or instance.name


def _build_providers_config(
    configs: list,
    wp_api_key: str,
    user_keys: dict[str, UserLlmKey],
    *,
    org_keys: dict[str, OrgModelProvider] | None = None,
    use_external_proxy: bool = False,
) -> dict:
    """Build the models.providers section for openclaw.json.

    configs: objects with .provider, .key_source, .selected_models
    (InstanceProviderConfig ORM or InstanceProviderConfigItem schema both work).
    Optionally reads .base_url / .api_type from config objects directly.
    """
    org_keys = org_keys or {}
    if use_external_proxy:
        proxy_url = (settings.LLM_PROXY_URL or "").rstrip("/")
    else:
        proxy_url = (settings.LLM_PROXY_INTERNAL_URL or settings.LLM_PROXY_URL or "").rstrip("/")
    providers: dict = {}
    # 默认项（is_default）move-to-front：稳定排序，其余相对顺序不变，
    # 使 _set_default_agent_model 取到的「第一个有模型的 provider」即为默认项。
    configs = sorted(configs, key=lambda c: 0 if getattr(c, "is_default", False) else 1)
    for cfg in configs:
        provider = cfg.provider
        cfg_api_type = getattr(cfg, "api_type", None)
        if is_codex_provider(provider):
            assert proxy_url, "LLM_PROXY_URL must be set (checked at startup)"
            entry = {
                "baseUrl": f"{proxy_url}/{provider}/v1",
                "apiKey": wp_api_key,
            }
        else:
            # org key 与个人 Key 一律经 LLM Proxy 转发：Proxy 按 instance+provider
            # 解析出真实凭据（OrgLlmKey / UserLlmKey 的 base_url、api_key），
            # 并记录用量（区分 key_source）、执行配额。不可把真实 base_url 直接
            # 写进实例配置，否则实例绕过 Proxy 直连上游，llm_usage_logs 无记录。
            if cfg.key_source == "personal" and provider not in user_keys:
                logger.warning("个人 Key 缺失，跳过 provider=%s", provider)
                continue
            assert proxy_url, "LLM_PROXY_URL must be set (checked at startup)"
            api_type = cfg_api_type or PROVIDER_API_TYPE.get(provider)
            skip_v1 = api_type in ("anthropic-messages", "google-generative-ai")
            entry = {
                "baseUrl": f"{proxy_url}/{provider}" if skip_v1 else f"{proxy_url}/{provider}/v1",
                "apiKey": wp_api_key,
            }

        uk = user_keys.get(provider)
        ok = org_keys.get(provider)
        api_type = cfg_api_type or PROVIDER_API_TYPE.get(provider) or (uk.api_type if uk else None) or (ok.api_type if ok else None)
        if api_type:
            entry["api"] = api_type

        selected_models = normalize_selected_models(provider, cfg.selected_models)
        entry["models"] = _to_openclaw_models(selected_models) if selected_models else []

        providers[provider] = entry
    return providers


def _docker_rewrite_urls(providers: dict) -> dict:
    """Docker 实例使用可连接的宿主机地址，避免依赖主 compose 网络内的服务名。"""
    for _provider_id, entry in providers.items():
        base_url = entry.get("baseUrl", "")
        if base_url:
            entry["baseUrl"] = _docker_rewrite_proxy_url(base_url)
    return providers


def _docker_rewrite_proxy_url(url: str) -> str:
    proxy_internal_url = (settings.LLM_PROXY_INTERNAL_URL or "").rstrip("/")
    proxy_external_url = (settings.LLM_PROXY_URL or "").rstrip("/")
    if proxy_internal_url and proxy_external_url and url.startswith(proxy_internal_url):
        url = f"{proxy_external_url}{url[len(proxy_internal_url):]}"
    return _docker_rewrite_url(url)


def _resolve_proxy_url(*, use_external_proxy: bool) -> str:
    if use_external_proxy:
        return (settings.LLM_PROXY_URL or "").rstrip("/")
    return (settings.LLM_PROXY_INTERNAL_URL or settings.LLM_PROXY_URL or "").rstrip("/")


# 当模型未携带 max_tokens（如网关 /models 未上报、或用户手动填写的模型名）时，
# OpenClaw 会用其内部默认上下文 token 数（DEFAULT_CONTEXT_TOKENS=200000）作为输出
# 预算，叠加 prompt 后极易超过模型上下文上限触发 400 context overflow。这里兜一个
# 与 OpenClaw 自托管默认一致的安全输出上限，避免请求超大输出。
DEFAULT_OPENCLAW_MAX_TOKENS = 8192


def _to_openclaw_models(selected: list[dict]) -> list[dict]:
    """Convert stored model metadata to OpenClaw models array format."""
    result = []
    for m in selected:
        item: dict = {"id": m["id"], "name": m.get("name", m["id"])}
        if m.get("context_window"):
            item["contextWindow"] = m["context_window"]
        item["maxTokens"] = m["max_tokens"] if m.get("max_tokens") else DEFAULT_OPENCLAW_MAX_TOKENS
        result.append(item)
    return result


def _api_type_to_hermes_api_mode(api_type: str | None) -> str:
    normalized = (api_type or "").strip().lower()
    if normalized == "anthropic-messages":
        return "anthropic_messages"
    if normalized == "bedrock-converse":
        return "bedrock_converse"
    if normalized == "codex-responses":
        return "codex_responses"
    return "chat_completions"


def _hermes_custom_provider_name(provider: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", provider.lower()).strip("-") or "default"
    return f"staffos-{slug}"


def _api_type_to_qwenpaw_chat_model(api_type: str | None) -> str:
    """Map provider api_type to QwenPaw's AgentScope ChatModel class name."""
    normalized = (api_type or "").strip().lower()
    if normalized == "anthropic-messages":
        return "AnthropicChatModel"
    if normalized == "google-generative-ai":
        return "GeminiChatModel"
    if normalized == "codex-responses":
        return "OpenAIResponseModel"
    return "OpenAIChatModel"


def _org_allowed_models_as_selected(
    cfg,
    org_keys: dict[str, OrgModelProvider],
) -> list[dict] | None:
    """把组织白名单转成实例的 selected_models。

    组织默认模型排在首位 —— _set_default_agent_model 取的就是 models[0]，
    这样实例里的 agents.defaults.model.primary 与组织默认保持一致。
    """
    ok = org_keys.get(cfg.provider)
    if ok is None:
        return None
    allowed = getattr(ok, "allowed_models", None)
    selected: list[dict] = []
    for item in allowed if isinstance(allowed, list) else []:
        if isinstance(item, str) and item.strip():
            selected.append({"id": item.strip(), "name": item.strip()})
        elif isinstance(item, dict):
            model_id = str(item.get("id", "") or item.get("name", "") or "").strip()
            if model_id:
                selected.append({"id": model_id, "name": str(item.get("name", "") or model_id)})

    default_model = getattr(ok, "default_model", None) if getattr(ok, "is_default", False) else None
    if default_model:
        selected = [
            {"id": default_model, "name": default_model},
            *[m for m in selected if m["id"] != default_model],
        ]
    return selected or None


async def _resolve_effective_llm_configs(
    instance: Instance, db: AsyncSession,
) -> tuple[list, dict[str, OrgModelProvider]]:
    """解析实例实际参与下发的 LLM 配置，返回 ``(configs, org_keys)``。

    **口径：组织级为准。** 管理端「模型」页（``system_llm_keys``）是凭据与模型白名单
    的唯一来源，智能体不再各存一份 —— 智能体级模型配置入口已下线。存量
    ``InstanceProviderConfig`` 里 ``key_source='org'`` 的行不再参与下发，否则会出现
    「用户在向导里勾了 A，实际下发的却是自动预置的 B」这类错配（DataAgent 侧的表现
    是每轮对话都报「选中的模型不存在」）。

    唯一保留的实例级配置是 ``key_source='personal'`` 的行：codex 的 Key 是本地 CLI 的
    哨兵值，凭据不在组织侧，丢掉它这类实例会一个可用 provider 都没有。

    四个引擎的 sync 共用这一份口径，任何一处单独改都会让引擎之间选出不同的供应商。
    """
    from types import SimpleNamespace

    ipc_result = await db.execute(
        select(InstanceProviderConfig).where(
            InstanceProviderConfig.instance_id == instance.id,
            not_deleted(InstanceProviderConfig),
        )
    )
    personal = [ipc for ipc in ipc_result.scalars().all() if ipc.key_source == "personal"]
    personal_providers = {ipc.provider for ipc in personal}

    org_result = await db.execute(
        select(OrgModelProvider).where(
            OrgModelProvider.is_active.is_(True),
            not_deleted(OrgModelProvider),
        )
    )
    org_keys = {op.provider: op for op in org_result.scalars().all()}

    configs: list = list(personal)
    for provider, org_key in org_keys.items():
        if provider in personal_providers:
            continue
        configs.append(SimpleNamespace(
            provider=provider,
            key_source="org",
            selected_models=None,
            base_url=None,
            api_type=None,
            # 默认项必须带上：_build_providers_config 的 move-to-front 排序与
            # _build_dataagent_provider_intent 的「只取一个」都靠它择优。
            is_default=bool(org_key.is_default),
        ))
    return configs, org_keys


def _parse_dotenv(raw: str | None) -> dict[str, str]:
    env: dict[str, str] = {}
    if not raw:
        return env
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        env[key] = value
    return env


def _dump_dotenv(env: dict[str, str]) -> str:
    lines = [f"{key}={json.dumps(value)}" for key, value in sorted(env.items())]
    return "\n".join(lines) + ("\n" if lines else "")


async def _discover_openai_compatible_model(base_url: str, api_key: str) -> str:
    normalized = base_url.rstrip("/")
    if not normalized:
        return ""
    url = normalized if normalized.endswith("/models") else f"{normalized}/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        import httpx

        async with httpx.AsyncClient(timeout=8.0, verify=True) as client:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            payload = resp.json()
    except Exception as e:
        logger.warning("Hermes 模型自动探测失败: base_url=%s error=%s", normalized, e)
        return ""

    data = payload.get("data")
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                model_id = str(item.get("id", "") or "").strip()
                if model_id:
                    return model_id
    return ""


async def _build_hermes_provider_payload(
    configs: list,
    *,
    wp_api_key: str,
    user_keys: dict[str, UserLlmKey],
    org_keys: dict[str, OrgModelProvider],
    use_external_proxy: bool,
    compute_provider: str | None = None,
) -> tuple[list[dict], dict[str, str], dict | None]:
    providers: list[dict] = []
    env_updates: dict[str, str] = {}
    primary: dict | None = None
    proxy_url = _resolve_proxy_url(use_external_proxy=use_external_proxy)

    for cfg in configs:
        cfg_api_type = getattr(cfg, "api_type", None)
        api_type = cfg_api_type or PROVIDER_API_TYPE.get(cfg.provider)
        # org key 与个人 Key 一律经 LLM Proxy 转发，使调用量被记录（区分 key_source）。
        assert proxy_url, "LLM_PROXY_URL must be set (checked at startup)"
        skip_v1 = api_type in ("anthropic-messages", "google-generative-ai")
        base_url = f"{proxy_url}/{cfg.provider}" if skip_v1 else f"{proxy_url}/{cfg.provider}/v1"
        api_key = wp_api_key
        env_key = HERMES_WP_API_KEY_ENV

        if compute_provider == "docker":
            base_url = _docker_rewrite_proxy_url(base_url)

        provider_name = _hermes_custom_provider_name(cfg.provider)
        selected_models = (
            normalize_selected_models(cfg.provider, cfg.selected_models)
            or _org_allowed_models_as_selected(cfg, org_keys)
        )
        model_id = selected_models[0]["id"] if selected_models else ""
        if not model_id and _api_type_to_hermes_api_mode(api_type) in {"chat_completions", "codex_responses"}:
            model_id = await _discover_openai_compatible_model(base_url.rstrip("/"), api_key)

        entry = {
            "name": provider_name,
            "base_url": base_url.rstrip("/"),
            "key_env": env_key,
            "api_mode": _api_type_to_hermes_api_mode(api_type),
        }
        if model_id:
            entry["model"] = model_id

        providers.append(entry)
        env_updates[env_key] = api_key

        if primary is None:
            primary = {
                "provider": f"custom:{provider_name}",
                "base_url": base_url.rstrip("/"),
                "model": model_id,
            }

    return providers, env_updates, primary


async def _resolve_write_inputs(
    instance: Instance, db: AsyncSession, configs: list,
) -> tuple[dict[str, UserLlmKey], bool]:
    """sync_* 三家写配置前共用的入参解析：个人 Key 与「是否走外部代理」。

    返回 ``(user_keys, use_external_proxy)``。
    """
    personal_providers = [c.provider for c in configs if c.key_source == "personal"]
    user_keys: dict[str, UserLlmKey] = {}
    if personal_providers:
        uk_result = await db.execute(
            select(UserLlmKey).where(
                UserLlmKey.user_id == instance.created_by,
                UserLlmKey.provider.in_(personal_providers),
                not_deleted(UserLlmKey),
            )
        )
        user_keys = {k.provider: k for k in uk_result.scalars().all()}

    cluster_result = await db.execute(
        select(Cluster).where(Cluster.id == instance.cluster_id, not_deleted(Cluster))
    )
    cluster = cluster_result.scalar_one_or_none()
    return user_keys, bool(cluster and cluster.proxy_endpoint)


async def _write_openclaw_runtime_config(
    instance: Instance,
    db: AsyncSession,
    configs: list,
    *,
    wp_api_key: str,
    user_keys: dict[str, UserLlmKey],
    org_keys: dict[str, OrgModelProvider],
    use_external_proxy: bool,
    restart_runtime_after_write: bool,
) -> None:
    """写 openclaw.json 的 models.providers 段。

    ``restart_runtime_after_write`` 收下但不用——OpenClaw 读配置不需要重启，
    签名与另外几家保持一致只是为了让分派方不必区别对待。
    """
    providers = _build_providers_config(
        configs, wp_api_key, user_keys,
        org_keys=org_keys, use_external_proxy=use_external_proxy,
    )
    if configs and not providers:
        raise AppException(
            code=50001,
            message="未生成任何 LLM Provider 配置，请检查团队 Key / 个人 Key 配置",
            status_code=500,
        )
    if instance.compute_provider == "docker":
        _docker_rewrite_urls(providers)

    async with remote_fs(instance, db) as fs:
        try:
            existing_json = await _read_config_file(fs)
        except ValueError as e:
            logger.error("openclaw.json 解析失败，中止写入以防覆盖原有配置: %s", e)
            raise AppException(
                code=50001,
                message=f"openclaw.json 无法解析，中止写入以保护现有配置: {e}",
                status_code=500,
            ) from e

        if existing_json is None:
            existing_json = {}

        if "models" not in existing_json:
            existing_json["models"] = {}
        existing_json["models"]["providers"] = providers

        _ensure_gateway_config(existing_json, instance)
        if "codex" in providers:
            existing_json["gateway"].setdefault("mode", "local")
        _set_default_agent_model(existing_json, providers)
        await _write_config_file(fs, existing_json)

    logger.info(
        "已写入 openclaw.json LLM 配置: instance=%s providers=%s",
        instance.name, list(providers.keys()),
    )


async def _write_hermes_runtime_config(
    instance: Instance,
    db: AsyncSession,
    configs: list,
    *,
    wp_api_key: str,
    user_keys: dict[str, UserLlmKey],
    org_keys: dict[str, OrgModelProvider],
    use_external_proxy: bool,
    restart_runtime_after_write: bool,
) -> None:
    providers, env_updates, primary = await _build_hermes_provider_payload(
        configs,
        wp_api_key=wp_api_key,
        user_keys=user_keys,
        org_keys=org_keys,
        use_external_proxy=use_external_proxy,
        compute_provider=instance.compute_provider,
    )
    if not providers or primary is None:
        raise AppException(
            code=50001,
            message="Hermes 未生成任何可用的 Provider 配置",
            status_code=500,
        )

    adapter = get_config_adapter("hermes")
    async with remote_fs(instance, db) as fs:
        existing_config = await adapter.read_config(fs) or {}
        model_cfg = existing_config.setdefault("model", {})
        model_cfg["provider"] = primary["provider"]
        model_cfg["base_url"] = primary["base_url"]
        if primary["model"]:
            model_cfg["default"] = primary["model"]
        existing_config["custom_providers"] = providers

        agent_cfg = existing_config.setdefault("agent", {})
        if not agent_cfg.get("reasoning_effort"):
            agent_cfg["reasoning_effort"] = "none"

        await adapter.write_config(fs, existing_config)

        current_env = _parse_dotenv(await fs.read_text(str(HERMES_ENV_REL)))
        stale_keys = [k for k in current_env if k.startswith("STAFFOS_") and k.endswith("_API_KEY")]
        for key in stale_keys:
            current_env.pop(key, None)
        # 平台写的密钥不再进 .env——那份文件还混着用户与引擎自己的变量，整份排不出
        # 备份包。剥掉之后 .env 仍要写回去：老实例上那几个 STAFFOS_*_API_KEY
        # 得真的消失，不然 hermes 加载 .env 时 override=True 会拿旧值盖掉新的。
        await fs.write_text(str(HERMES_ENV_REL), _dump_dotenv(current_env))
        if env_updates:
            await fs.write_text(
                str(HERMES_STAFFOS_ENV_REL), _dump_dotenv(env_updates), mode=0o600,
            )
        else:
            await fs.remove(str(HERMES_STAFFOS_ENV_REL))

    if restart_runtime_after_write:
        # A successful write supersedes any previous pending marker. Clear it
        # before restarting so stale pending state does not route Hermes back
        # through recovery while applying a freshly written config.
        if getattr(instance, "llm_config_pending", False):
            instance.llm_config_pending = False
            await db.flush()
        try:
            await adapter.restart(instance, db)
        except Exception as e:
            logger.warning("Hermes LLM 配置写入后重启失败: %s", e, exc_info=True)


async def _sync_qwenpaw_agent_active_model(fs: RemoteFS, active: dict) -> None:
    """同步更新容器中所有 agent.json 的 active_model 字段。

    QwenPaw ``runtime/builder.py`` 在构建每轮对话时，**先读** per-agent
    ``agent.json`` 的 ``active_model``，只有该字段缺失或为空时才回退到
    全局 ``providers/active_model.json``。若 ``agent.json`` 残留旧值
    （上次同步写入、或用户经 ``/model switch`` 切过），仅更新全局文件
    不会生效——agent 仍用旧模型。

    本函数遍历 ``.qwenpaw/workspaces/*/agent.json``，把每个文件的
    ``active_model`` 更新为新的全局 active 值。读取/解析/写入失败的单
    个 agent 只记 warning 不中断，避免一个坏文件阻塞整个容器同步。
    """
    workspaces_rel = ".qwenpaw/workspaces"
    entries = await fs.list_dir(workspaces_rel)
    if not entries:
        return

    for entry in entries:
        if not entry.get("is_dir"):
            continue
        agent_name = entry["name"]
        agent_json_rel = f"{workspaces_rel}/{agent_name}/agent.json"
        raw = await fs.read_text(agent_json_rel)
        if raw is None:
            continue
        try:
            agent_cfg = json.loads(raw) if raw.strip() else {}
            if not isinstance(agent_cfg, dict):
                logger.warning(
                    "agent.json 根节点不是对象，跳过 active_model 同步: %s",
                    agent_json_rel,
                )
                continue
        except json.JSONDecodeError:
            logger.warning(
                "agent.json 解析失败，跳过 active_model 同步: %s",
                agent_json_rel,
            )
            continue

        old_active = agent_cfg.get("active_model")
        if old_active == active:
            continue

        agent_cfg["active_model"] = active
        await fs.write_text(
            agent_json_rel,
            json.dumps(agent_cfg, indent=2, ensure_ascii=False),
        )
        logger.info(
            "已同步 agent.json active_model: agent=%s old=%s new=%s",
            agent_name, old_active, active,
        )


async def _build_qwenpaw_provider_payload(
    configs: list,
    *,
    wp_api_key: str,
    org_keys: dict[str, OrgModelProvider],
    use_external_proxy: bool,
    compute_provider: str | None = None,
) -> tuple[list[dict], dict | None]:
    """Build QwenPaw custom provider file payloads and the active model slot.

    QwenPaw providers live as individual JSON files under
    ``{SECRET_DIR}/providers/custom/{id}.json``; plaintext api_key is
    re-encrypted transparently by QwenPaw on first load.
    """
    providers: list[dict] = []
    active: dict | None = None
    proxy_url = _resolve_proxy_url(use_external_proxy=use_external_proxy)
    # 默认项（is_default）move-to-front：稳定排序，其余相对顺序不变，
    # 使 active 取到的「第一个有 model_id 的 provider」即为默认项。
    # 与 _build_providers_config 的 move-to-front 保持同一口径。
    configs = sorted(configs, key=lambda c: 0 if getattr(c, "is_default", False) else 1)

    for cfg in configs:
        cfg_api_type = getattr(cfg, "api_type", None)
        api_type = cfg_api_type or PROVIDER_API_TYPE.get(cfg.provider)
        # org key 与个人 Key 一律经 LLM Proxy 转发，使调用量被记录（区分 key_source）。
        assert proxy_url, "LLM_PROXY_URL must be set (checked at startup)"
        skip_v1 = api_type in ("anthropic-messages", "google-generative-ai")
        base_url = f"{proxy_url}/{cfg.provider}" if skip_v1 else f"{proxy_url}/{cfg.provider}/v1"

        if compute_provider == "docker":
            base_url = _docker_rewrite_proxy_url(base_url)

        # 与 hermes 使用同一 staffos-<slug> 命名规则
        provider_id = _hermes_custom_provider_name(cfg.provider)
        chat_model = _api_type_to_qwenpaw_chat_model(api_type)
        selected_models = (
            normalize_selected_models(cfg.provider, cfg.selected_models)
            or _org_allowed_models_as_selected(cfg, org_keys)
        )
        model_id = selected_models[0]["id"] if selected_models else ""
        if not model_id and chat_model in {"OpenAIChatModel", "OpenAIResponseModel"}:
            model_id = await _discover_openai_compatible_model(base_url.rstrip("/"), wp_api_key)

        models = [
            {"id": m["id"], "name": m.get("name", m["id"])}
            for m in (selected_models or [])
        ]
        if model_id and not any(m["id"] == model_id for m in models):
            models.append({"id": model_id, "name": model_id})

        providers.append({
            "id": provider_id,
            "name": provider_id,
            "base_url": base_url.rstrip("/"),
            "api_key": wp_api_key,
            "chat_model": chat_model,
            "models": models,
            "is_custom": True,
            "require_api_key": True,
            "support_model_discovery": False,
            "support_connection_check": False,
        })

        if active is None and model_id:
            active = {"provider_id": provider_id, "model": model_id}

    return providers, active


async def _write_qwenpaw_runtime_config(
    instance: Instance,
    db: AsyncSession,
    configs: list,
    *,
    wp_api_key: str,
    user_keys: dict[str, UserLlmKey],
    org_keys: dict[str, OrgModelProvider],
    use_external_proxy: bool,
    restart_runtime_after_write: bool,
) -> None:
    from app.services.instance_carrier import is_guest

    if is_guest(instance):
        # provider 凭证是**容器级**的（.qwenpaw/.secret/providers 不分 agent）。
        # 客居实例往里写等于拿自己的密钥覆盖掉整个宿主，同容器里其它租户的
        # 员工会集体切到这份配置上；重启更是全容器的。宿主的凭证由宿主自己维护。
        logger.info(
            "客居实例跳过 QwenPaw provider 写入（凭证由宿主 %s 统一维护）: %s",
            instance.host_instance_id, instance.name,
        )
        return

    providers, active = await _build_qwenpaw_provider_payload(
        configs,
        wp_api_key=wp_api_key,
        org_keys=org_keys,
        use_external_proxy=use_external_proxy,
        compute_provider=instance.compute_provider,
    )
    if not providers:
        raise AppException(
            code=50001,
            message="QwenPaw 未生成任何可用的 Provider 配置",
            status_code=500,
        )

    new_ids = [p["id"] for p in providers]
    async with remote_fs(instance, db) as fs:
        # 依据托管清单清理上次同步残留的 provider 文件（QwenPaw 无整表覆盖入口）
        old_ids: list[str] = []
        manifest_raw = await fs.read_text(QWENPAW_MANAGED_MANIFEST_REL)
        if manifest_raw:
            try:
                parsed = json.loads(manifest_raw)
                if isinstance(parsed, dict) and isinstance(parsed.get("provider_ids"), list):
                    old_ids = [str(pid) for pid in parsed["provider_ids"]]
            except json.JSONDecodeError:
                logger.warning("QwenPaw 托管清单解析失败，跳过残留清理: instance=%s", instance.name)

        for stale_id in set(old_ids) - set(new_ids):
            await fs.remove(f"{QWENPAW_PROVIDERS_ROOT_REL}/custom/{stale_id}.json")

        for provider in providers:
            # 0600：这些文件里带着明文 api_key。与 RuntimeSpec.secret_files 里的
            # 登记配套 —— 只做一件都留着口子（权限收紧了但备份带走明文，
            # 或者备份干净了但同容器里谁都能读）。
            await fs.write_text(
                f"{QWENPAW_PROVIDERS_ROOT_REL}/custom/{provider['id']}.json",
                json.dumps(provider, indent=2, ensure_ascii=False),
                mode=0o600,
            )

        if active is not None:
            await fs.write_text(
                f"{QWENPAW_PROVIDERS_ROOT_REL}/active_model.json",
                json.dumps(active, indent=2, ensure_ascii=False),
            )
            # QwenPaw runtime/builder.py 优先读 per-agent agent.json 的
            # active_model，只有 agent.json 没有该字段时才回退到全局
            # providers/active_model.json。若 agent.json 残留旧的
            # active_model（如上次同步时写入、或用户经 /model switch 切
            # 过），全局更新不会生效，agent 仍用旧模型。这里同步更新容器
            # 中所有 agent.json 的 active_model 字段。
            await _sync_qwenpaw_agent_active_model(fs, active)

        await fs.write_text(
            QWENPAW_MANAGED_MANIFEST_REL,
            json.dumps({"provider_ids": new_ids}, indent=2, ensure_ascii=False),
        )

        # 落盘只对**下一次冷启动**有效：ProviderManager 是进程级单例，凭证只在第一
        # 次 get_instance() 时读一遍，之后没有 watcher 会重读。同一份意图再经引擎
        # 自己的 /api/models 推一遍，当前进程立刻用上新凭证，省掉一次容器重启。
        applied_live = await _apply_qwenpaw_providers_live(
            instance, fs, providers, active,
            stale_ids=sorted(set(old_ids) - set(new_ids)),
        )

    if restart_runtime_after_write:
        if getattr(instance, "llm_config_pending", False):
            instance.llm_config_pending = False
            await db.flush()
        if applied_live:
            # 引擎内存已经是新配置了，重启只会白白掐断在跑的对话。
            return
        from app.services import shared_host

        if shared_host.is_service_managed(instance.slug):
            # 按服务对待的宿主，容器归 docker compose，后端不受理它的重启
            # （见 :mod:`app.services.shared_host`）。这里必须**明说**，不能沿用
            # 下面那条 warning：它的文案是「重启失败」，而实际情况是「平台按设计
            # 不重启」，两者的处置完全不同——前者会让人去查 docker，后者只需要
            # 运维补一条 compose 命令。不说清楚，宿主里所有内置智能体会一直报
            # 「运行失败：Internal error」，而日志里看不出该做什么。
            logger.error(
                "共享宿主 %s 的 LLM 配置已写入，但热下发没成功、且它按服务对待，"
                "后端不重启它——引擎要重启后才会加载新的 provider。请在部署目录执行 "
                "docker compose restart %s，在那之前该宿主上的内置智能体没有可用模型。",
                instance.slug, _COMPOSE_SHARED_HOST_SERVICE,
            )
            return
        adapter = get_config_adapter("qwenpaw")
        try:
            await adapter.restart(instance, db)
        except Exception as e:
            logger.warning("QwenPaw LLM 配置写入后重启失败: %s", e, exc_info=True)


async def _apply_qwenpaw_providers_live(
    instance: Instance,
    fs: RemoteFS,
    providers: list[dict],
    active: dict | None,
    *,
    stale_ids: list[str],
) -> bool:
    """把刚写盘的那份 provider 意图同时推进正在跑的引擎，返回是否成功。

    **写盘那份不能省。** 它是冷启动的唯一来源，也是引擎连不上（容器还没起来、鉴权
    拦住直连、老版本没有这套接口）时的兜底——热下发失败就回落到「写完重启」的老路。
    两条路用的是同一份 ``providers`` / ``active``，不会各算各的。

    失败只记 warning：调用方拿到 ``False`` 会去重启，重启后引擎从磁盘读到的是同一份
    配置，结果一致。所以这里没有任何值得让整个同步失败的错误。
    """
    from app.services.runtime import qwenpaw_agent_api

    try:
        await qwenpaw_agent_api.apply_providers(
            fs, providers, active,
            stale_ids=stale_ids,
            port=qwenpaw_agent_api.gateway_port_for("qwenpaw"),
        )
    except Exception as e:  # noqa: BLE001 — 热下发是优化路径，失败回落重启
        logger.warning(
            "QwenPaw provider 热下发失败，回落到写盘 + 重启: instance=%s error=%s",
            instance.name, e,
        )
        return False
    logger.info(
        "QwenPaw provider 已热下发到引擎，无需重启: instance=%s providers=%s",
        instance.name, [p["id"] for p in providers],
    )
    return True


async def _get_running_pod(k8s: K8sClient, instance: Instance) -> str | None:
    """Find a running Pod for the instance (only used by restart_runtime for kill)."""
    label_selector = f"app.kubernetes.io/name={_k8s_name(instance)}"
    pods = await k8s.list_pods(instance.namespace, label_selector)
    running = [p for p in pods if p["phase"] == "Running"]
    return running[0]["name"] if running else None


async def _get_k8s_client(instance: Instance, db: AsyncSession) -> K8sClient | None:
    cluster_result = await db.execute(
        select(Cluster).where(Cluster.id == instance.cluster_id, not_deleted(Cluster))
    )
    cluster = cluster_result.scalar_one_or_none()
    if not cluster or not cluster.is_k8s or not cluster.credentials_encrypted:
        return None
    api_client = await k8s_manager.get_or_create(cluster.id, cluster.credentials_encrypted)
    return K8sClient(api_client)



def _ensure_gateway_config(config: dict, instance: Instance) -> None:
    """Ensure gateway config is correct for reverse-proxy (Ingress) deployments.

    - gateway.auth.token: shared secret for Control UI WebSocket auth
    - gateway.auth.rateLimit: brute-force auth mitigation for non-loopback binds
    - gateway.trustedProxies: Ingress Controller IPs for header forwarding
    - gateway.controlUi.dangerouslyDisableDeviceAuth: skip device identity pairing
    - gateway.controlUi.dangerouslyAllowHostHeaderOriginFallback: version-aware preserve
    """
    if "gateway" not in config:
        config["gateway"] = {}
    gw = config["gateway"]

    # gateway.token (legacy) -> gateway.auth.token
    gw.pop("token", None)
    if instance.proxy_token:
        gw.setdefault("auth", {})["token"] = instance.proxy_token

    auth = gw.setdefault("auth", {})
    if "rateLimit" not in auth:
        auth["rateLimit"] = {"maxAttempts": 10, "windowMs": 60000, "lockoutMs": 300000}

    if "trustedProxies" not in gw:
        gw["trustedProxies"] = list(TRUSTED_PROXY_CIDRS)

    control_ui = gw.setdefault("controlUi", {})
    control_ui["dangerouslyDisableDeviceAuth"] = True
    if "dangerouslyAllowHostHeaderOriginFallback" in control_ui:
        control_ui["dangerouslyAllowHostHeaderOriginFallback"] = True


def _set_default_agent_model(config: dict, providers: dict) -> None:
    """Set agents.defaults.model.primary from the first configured provider/model.

    OpenClaw uses this field to decide which model handles conversations.
    Format: "provider/model-id" (e.g. "minimax-openai/MiniMax-M2.5").
    """
    if not providers:
        return

    for provider_name, provider_cfg in providers.items():
        models = provider_cfg.get("models", [])
        if models:
            model_id = models[0].get("id", "")
            if model_id:
                primary = f"{provider_name}/{model_id}"
                agents = config.setdefault("agents", {})
                defaults = agents.setdefault("defaults", {})
                defaults["model"] = {"primary": primary}
                return

    logger.warning(
        "openclaw_llm_config: no model ids on configured providers, "
        "skipped updating agents.defaults.model",
    )


async def _read_config_file(fs: RemoteFS) -> dict | None:
    """Read openclaw.json from Pod via exec.

    Returns:
        dict  - parsed config on success
        None  - file doesn't exist (safe to create from scratch)

    Raises:
        ValueError - file exists but cannot be parsed (must NOT overwrite)
    """
    raw = await fs.read_text(str(OPENCLAW_CONFIG_REL))
    if raw is None:
        return None

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass

    try:
        return json.loads(strip_jsonc(raw))
    except json.JSONDecodeError as e:
        raise ValueError(
            f"openclaw.json 格式无法解析（已尝试去除注释）: {e}"
        ) from e


async def _write_config_file(fs: RemoteFS, data: dict) -> None:
    """Write openclaw.json to Pod via exec."""
    ensure_exec_security(data)
    await fs.write_text(
        str(OPENCLAW_CONFIG_REL),
        json.dumps(data, indent=2, ensure_ascii=False),
    )


async def read_openclaw_providers(
    instance: Instance, db: AsyncSession
) -> OpenClawConfigResponse:
    """Read openclaw.json via exec and enrich with DB key source info."""
    async with remote_fs(instance, db) as fs:
        try:
            raw_json = await _read_config_file(fs)
        except ValueError as e:
            logger.warning("读取 openclaw.json 解析失败: %s", e)
            raw_json = None

    if not raw_json:
        return OpenClawConfigResponse(data_source="nfs", providers=[])

    pod_providers: dict = raw_json.get("models", {}).get("providers", {})
    if not pod_providers:
        return OpenClawConfigResponse(data_source="nfs", providers=[])

    proxy_hosts = [
        h for h in (
            (settings.LLM_PROXY_INTERNAL_URL or "").rstrip("/"),
            (settings.LLM_PROXY_URL or "").rstrip("/"),
        ) if h
    ]

    ipc_result = await db.execute(
        select(InstanceProviderConfig).where(
            InstanceProviderConfig.instance_id == instance.id,
            not_deleted(InstanceProviderConfig),
        )
    )
    ipc_map = {c.provider: c for c in ipc_result.scalars().all()}

    user_keys_result = await db.execute(
        select(UserLlmKey).where(
            UserLlmKey.user_id == instance.created_by,
            not_deleted(UserLlmKey),
        )
    )
    user_keys = {k.provider: k for k in user_keys_result.scalars().all()}

    entries: list[OpenClawProviderEntry] = []
    for provider, prov_cfg in pod_providers.items():
        base_url = prov_cfg.get("baseUrl", "")
        is_proxy = any(h in base_url for h in proxy_hosts)

        key_source: str | None = None
        api_key_masked: str | None = None

        ipc = ipc_map.get(provider)
        if ipc:
            key_source = ipc.key_source
        elif is_proxy:
            key_source = "org"
        else:
            key_source = "personal"

        if key_source == "personal":
            uk = user_keys.get(provider)
            if uk:
                api_key_masked = mask_personal_key(uk.provider, uk.api_key)

        entries.append(OpenClawProviderEntry(
            provider=provider,
            base_url=base_url,
            is_proxy=is_proxy,
            key_source=key_source,
            api_key_masked=api_key_masked,
        ))

    return OpenClawConfigResponse(data_source="nfs", providers=entries)


def _from_openclaw_models(models: list[dict]) -> list[dict]:
    """Convert OpenClaw models array back to stored format (camelCase -> snake_case)."""
    result = []
    for m in models:
        item: dict = {"id": m["id"], "name": m.get("name", m["id"])}
        if m.get("contextWindow"):
            item["context_window"] = m["contextWindow"]
        if m.get("maxTokens"):
            item["max_tokens"] = m["maxTokens"]
        result.append(item)
    return result


async def read_instance_llm_configs(
    instance: Instance, db: AsyncSession, current_user_id: str,
) -> list[dict]:
    """Read LLM provider configs from DB (InstanceProviderConfig) + Pod openclaw.json.

    Returns a list of dicts suitable for InstanceProviderConfigEntry.
    """
    ipc_result = await db.execute(
        select(InstanceProviderConfig).where(
            InstanceProviderConfig.instance_id == instance.id,
            not_deleted(InstanceProviderConfig),
        )
    )
    ipc_map = {c.provider: c for c in ipc_result.scalars().all()}

    org_result = await db.execute(
        select(OrgModelProvider).where(
            OrgModelProvider.is_active.is_(True),
            not_deleted(OrgModelProvider),
        )
    )
    org_providers = {op.provider for op in org_result.scalars().all()}

    user_keys_result = await db.execute(
        select(UserLlmKey).where(
            UserLlmKey.user_id == current_user_id,
            not_deleted(UserLlmKey),
        )
    )
    user_keys = {k.provider: k for k in user_keys_result.scalars().all()}

    all_providers = set(ipc_map.keys()) if ipc_map else org_providers

    def _order_key(provider: str) -> tuple[int, str]:
        ipc = ipc_map.get(provider)
        return (0 if (ipc and ipc.is_default) else 1, provider)

    entries: list[dict] = []
    for provider in sorted(all_providers, key=_order_key):
        ipc = ipc_map.get(provider)
        key_source = ipc.key_source if ipc else "org"
        selected_models = normalize_selected_models(
            provider, ipc.selected_models if ipc else None,
        )

        uk = user_keys.get(provider)
        personal_key_masked: str | None = None
        if key_source == "personal" and uk:
            personal_key_masked = mask_personal_key(uk.provider, uk.api_key)

        entries.append({
            "provider": provider,
            "key_source": key_source,
            "selected_models": selected_models,
            "personal_key_masked": personal_key_masked,
            "base_url": (ipc.base_url if ipc else None) or (uk.base_url if uk else None),
            "api_type": (ipc.api_type if ipc else None) or (uk.api_type if uk else None),
            "is_default": bool(ipc.is_default) if ipc else False,
        })

    return entries


async def write_instance_llm_configs(
    instance: Instance, db: AsyncSession, configs: list, current_user_id: str,
) -> bool:
    """Write LLM provider configs to DB and apply runtime-specific config files.

    configs: list of InstanceProviderConfigItem (or anything with .provider, .key_source, .selected_models)

    Returns True if config was fully applied to the Pod, False if DB was committed
    but Pod write failed (pending — will be applied on next restart).
    """
    wp_api_key = instance_gateway_token.gateway_token(instance)

    existing_result = await db.execute(
        select(InstanceProviderConfig).where(
            InstanceProviderConfig.instance_id == instance.id,
            not_deleted(InstanceProviderConfig),
        )
    )
    existing_map = {ipc.provider: ipc for ipc in existing_result.scalars().all()}

    new_providers = set()
    for cfg in configs:
        new_providers.add(cfg.provider)
        selected_models = normalize_selected_models(cfg.provider, cfg.selected_models)
        cfg_base_url = getattr(cfg, "base_url", None)
        cfg_api_type = getattr(cfg, "api_type", None)
        cfg_is_default = bool(getattr(cfg, "is_default", False))
        existing = existing_map.get(cfg.provider)
        if existing:
            existing.key_source = cfg.key_source
            existing.selected_models = selected_models
            existing.base_url = cfg_base_url
            existing.api_type = cfg_api_type
            existing.is_default = cfg_is_default
        else:
            db.add(InstanceProviderConfig(
                instance_id=instance.id,
                provider=cfg.provider,
                key_source=cfg.key_source,
                selected_models=selected_models,
                base_url=cfg_base_url,
                api_type=cfg_api_type,
                is_default=cfg_is_default,
            ))

    for provider, ipc in existing_map.items():
        if provider not in new_providers:
            ipc.soft_delete()

    await db.commit()

    personal_providers = [c.provider for c in configs if c.key_source == "personal"]
    user_keys: dict[str, UserLlmKey] = {}
    if personal_providers:
        uk_result = await db.execute(
            select(UserLlmKey).where(
                UserLlmKey.user_id == current_user_id,
                UserLlmKey.provider.in_(personal_providers),
                not_deleted(UserLlmKey),
            )
        )
        user_keys = {k.provider: k for k in uk_result.scalars().all()}
    org_providers = [c.provider for c in configs if c.key_source == "org"]
    org_keys: dict[str, OrgModelProvider] = {}
    if org_providers:
        ok_result = await db.execute(
            select(OrgModelProvider).where(
                    OrgModelProvider.provider.in_(org_providers),
                OrgModelProvider.is_active.is_(True),
                not_deleted(OrgModelProvider),
            )
        )
        org_keys = {k.provider: k for k in ok_result.scalars().all()}

    cluster_result = await db.execute(
        select(Cluster).where(Cluster.id == instance.cluster_id, not_deleted(Cluster))
    )
    cluster = cluster_result.scalar_one_or_none()
    use_external = bool(cluster and cluster.proxy_endpoint)

    adapter = _llm_config_adapter(instance)
    try:
        if adapter is None:
            logger.info("实例 %s runtime=%s 暂不支持运行时 LLM 配置注入", instance.name, instance.runtime)
        else:
            await adapter.write_llm_config(
                instance,
                db,
                configs,
                wp_api_key=wp_api_key,
                user_keys=user_keys,
                org_keys=org_keys,
                use_external_proxy=use_external,
                restart_runtime_after_write=True,
            )
    except NFSMountError:
        logger.warning(
            "Pod 不可用，LLM 配置已保存到 DB，标记 pending: instance=%s",
            instance.name,
        )
        instance.llm_config_pending = True
        await db.commit()
        return False

    instance.llm_config_pending = False
    logger.info(
        "write_instance_llm_configs: instance=%s runtime=%s providers=%s",
        instance.name, instance.runtime, [cfg.provider for cfg in configs],
    )
    return True


async def sync_openclaw_llm_config(instance: Instance, db: AsyncSession) -> None:
    """Write LLM config to openclaw.json via NFS.

    Reads from InstanceProviderConfig + OrgModelProvider to build provider list.
    org  -> proxy URL + proxy token
    personal -> provider base URL + real API key
    """
    configs, org_keys = await _resolve_effective_llm_configs(instance, db)

    if not configs:
        logger.info("实例 %s 无 LLM 配置，跳过写入", instance.name)
        return

    user_keys, use_external = await _resolve_write_inputs(instance, db, configs)

    await _write_openclaw_runtime_config(
        instance,
        db,
        configs,
        wp_api_key=instance_gateway_token.gateway_token(instance),
        user_keys=user_keys,
        org_keys=org_keys,
        use_external_proxy=use_external,
        # OpenClaw 读配置不需要重启，收下只为与另外三家同形
        restart_runtime_after_write=False,
    )


async def purge_inherited_llm_credentials(instance: Instance, db: AsyncSession) -> None:
    """删除运行时里遗留的 LLM Provider 凭证载体。

    克隆恢复是整包解压覆盖，源实例的 provider 凭证（apiKey 即源实例的 wp_api_key）
    会被带到副本上。sync_* 在实例与组织都没有任何 provider 配置时会提前返回、不做
    覆盖，残留就留在副本上继续以源实例身份计费。调用方在 sync 之前先清一次，保证
    结果「要么是副本自己的配置，要么没有配置」，不会出现指向源实例的凭证。

    幂等：文件不存在时 fs.remove 是 no-op，配置里没有对应段落时不重写。
    """
    adapter = _llm_config_adapter(instance)
    if adapter is None:
        logger.info(
            "runtime=%s 无遗留 LLM 凭证清理逻辑，跳过: instance=%s",
            instance.runtime, instance.name,
        )
        return
    await adapter.purge_llm_credentials(instance, db)


async def _purge_openclaw_credentials(instance: Instance, db: AsyncSession) -> None:
    async with remote_fs(instance, db) as fs:
        try:
            config = await _read_config_file(fs)
        except ValueError as e:
            logger.warning("清理遗留 LLM 凭证: openclaw.json 解析失败: %s", e)
            return
        if not config:
            return
        models = config.get("models")
        if isinstance(models, dict) and models.pop("providers", None) is not None:
            await _write_config_file(fs, config)
            logger.info("已清除遗留 provider 凭证: instance=%s runtime=openclaw", instance.name)


async def _purge_hermes_credentials(instance: Instance, db: AsyncSession) -> None:
    adapter = get_config_adapter("hermes")
    async with remote_fs(instance, db) as fs:
        config = await adapter.read_config(fs)
        if config and config.pop("custom_providers", None) is not None:
            await adapter.write_config(fs, config)
        env = _parse_dotenv(await fs.read_text(str(HERMES_ENV_REL)))
        stale = [k for k in env if k.startswith("STAFFOS_") and k.endswith("_API_KEY")]
        for key in stale:
            env.pop(key, None)
        if stale:
            await fs.write_text(str(HERMES_ENV_REL), _dump_dotenv(env))
        # 拆出去的那份整份都是平台写的密钥，直接删
        await fs.remove(str(HERMES_STAFFOS_ENV_REL))
        logger.info("已清除遗留 provider 凭证: instance=%s runtime=hermes", instance.name)


async def _purge_qwenpaw_credentials(instance: Instance, db: AsyncSession) -> None:
    async with remote_fs(instance, db) as fs:
        # 托管清单本身也来自源实例，正好列出了要删的 provider 文件
        provider_ids: list[str] = []
        manifest_raw = await fs.read_text(QWENPAW_MANAGED_MANIFEST_REL)
        if manifest_raw:
            try:
                parsed = json.loads(manifest_raw)
                if isinstance(parsed, dict) and isinstance(parsed.get("provider_ids"), list):
                    provider_ids = [str(pid) for pid in parsed["provider_ids"]]
            except json.JSONDecodeError:
                logger.warning(
                    "QwenPaw 托管清单解析失败，跳过遗留凭证清理: instance=%s", instance.name,
                )
        for provider_id in provider_ids:
            await fs.remove(f"{QWENPAW_PROVIDERS_ROOT_REL}/custom/{provider_id}.json")
        await fs.remove(f"{QWENPAW_PROVIDERS_ROOT_REL}/active_model.json")
        await fs.remove(QWENPAW_MANAGED_MANIFEST_REL)
        logger.info(
            "已清除遗留 provider 凭证: instance=%s runtime=qwenpaw ids=%s",
            instance.name, provider_ids,
        )


async def _purge_dataagent_credentials(instance: Instance, db: AsyncSession) -> None:
    # 平台写的只有明文意图文件，删掉它就切断了 bridge 下次启动的凭证来源。
    # 引擎自己那份加密 provider 记录是克隆恢复带过来的，无法从卷外解密改写；
    # bridge 会在下次同步时按同名 provider 覆盖它（认领逻辑见 provisioner.ts）。
    async with remote_fs(instance, db) as fs:
        await fs.remove(DATAAGENT_PROVIDER_INTENT_REL)
    logger.info(
        "已清除遗留 provider 意图: instance=%s runtime=dataagent", instance.name,
    )


async def sync_runtime_llm_config(
    instance: Instance,
    db: AsyncSession,
    *,
    restart_runtime_after_write: bool = True,
) -> None:
    """Apply LLM config snapshot to the runtime's native config files.

    ``restart_runtime_after_write=False`` 供调用方在同一批次里还要改别的配置、
    打算最后统一重启一次的场景使用（如克隆恢复后的身份重置）。OpenClaw 的
    同步本就不重启，该参数对它无影响。
    """
    adapter = _llm_config_adapter(instance)
    if adapter is None:
        logger.info("runtime=%s 暂不支持自动同步 LLM 配置，跳过 instance=%s", instance.runtime, instance.name)
        return
    await adapter.sync_llm_config(
        instance, db, restart_runtime_after_write=restart_runtime_after_write,
    )


async def sync_hermes_llm_config(
    instance: Instance,
    db: AsyncSession,
    *,
    restart_runtime_after_write: bool = True,
) -> None:
    """Write saved LLM config to Hermes config.yaml and .hermes/.env."""

    configs, org_keys = await _resolve_effective_llm_configs(instance, db)

    if not configs:
        logger.info("实例 %s 无 LLM 配置，跳过写入", instance.name)
        return

    user_keys, use_external = await _resolve_write_inputs(instance, db, configs)

    await _write_hermes_runtime_config(
        instance,
        db,
        configs,
        wp_api_key=instance_gateway_token.gateway_token(instance),
        user_keys=user_keys,
        org_keys=org_keys,
        use_external_proxy=use_external,
        restart_runtime_after_write=restart_runtime_after_write,
    )


async def sync_qwenpaw_llm_config(
    instance: Instance,
    db: AsyncSession,
    *,
    restart_runtime_after_write: bool = True,
) -> None:
    """Write saved LLM config to QwenPaw provider files under the secret dir."""

    configs, org_keys = await _resolve_effective_llm_configs(instance, db)

    if not configs:
        logger.info("实例 %s 无 LLM 配置，跳过写入", instance.name)
        return

    user_keys, use_external = await _resolve_write_inputs(instance, db, configs)

    await _write_qwenpaw_runtime_config(
        instance,
        db,
        configs,
        wp_api_key=instance_gateway_token.gateway_token(instance),
        user_keys=user_keys,
        org_keys=org_keys,
        use_external_proxy=use_external,
        restart_runtime_after_write=restart_runtime_after_write,
    )
    logger.info(
        "已写入 QwenPaw LLM 配置: instance=%s providers=%s",
        instance.name, [cfg.provider for cfg in configs],
    )


async def qwenpaw_llm_config_present(instance: Instance, db: AsyncSession) -> bool:
    """QwenPaw 容器里那份 provider 配置还在不在。

    落盘的配置不跟着实例记录走。宿主被换成 compose 托管的那个容器、或数据目录被
    重建之后，``instances.llm_config_pending`` 仍然是 ``False``（平台以为写过了），
    而 ``.secret/providers`` 已经空了。引擎在 ``runtime/builder.py`` 建 agent 时会
    因此抛 ``No active model configured``，经渠道基类统一改写成 ``Internal error``
    发回平台——用户侧看到的就是每一轮对话都「运行失败：Internal error」，且从这条
    文本完全看不出缺的是模型配置。

    判据是三样齐全：托管清单、清单列出的每个 provider 文件、``active_model.json``。
    少任何一个都算不在——引擎只要挑不出可用模型，行为就跟一个都没有一样。

    读不到容器（离线、docker 不可用）时返回 ``True``：「探不到」不是「缺失」，凭它
    去重下发只会在实例离线时反复空跑，还可能把运行时重启一遍。
    """
    if instance.runtime != "qwenpaw":
        return True
    try:
        async with remote_fs(instance, db) as fs:
            manifest_raw = await fs.read_text(QWENPAW_MANAGED_MANIFEST_REL)
            if not manifest_raw:
                return False
            try:
                parsed = json.loads(manifest_raw)
            except json.JSONDecodeError:
                return False
            provider_ids = parsed.get("provider_ids") if isinstance(parsed, dict) else None
            if not isinstance(provider_ids, list) or not provider_ids:
                return False
            for provider_id in provider_ids:
                if not await fs.exists(
                    f"{QWENPAW_PROVIDERS_ROOT_REL}/custom/{provider_id}.json"
                ):
                    return False
            return await fs.exists(f"{QWENPAW_PROVIDERS_ROOT_REL}/active_model.json")
    except Exception as e:  # noqa: BLE001 — 探不到一律按「在」处理，见上文
        logger.debug(
            "QwenPaw provider 配置探测失败，按存在处理: instance=%s error=%s",
            instance.name, e,
        )
        return True


def _api_type_to_dataagent_api_format(api_type: str | None) -> str:
    """provider 的 api_type → DataAgent 的 apiFormat。

    DataAgent 只认两种（``server/types/provider.ts`` 的 ApiFormatSchema）：
    ``messages_compatible`` 走 Anthropic 的 /v1/messages，其余一律
    ``openai_chat`` 走 /v1/chat/completions。给了枚举外的值 zod 会整条 400，
    provider 同步会静默失败，所以这里必须收敛。
    """
    normalized = (api_type or "").strip().lower()
    return "messages_compatible" if normalized == "anthropic-messages" else "openai_chat"


def _dataagent_provider_endpoint(
    cfg,
    *,
    proxy_url: str,
    compute_provider: str | None,
) -> tuple[str, str]:
    """一个 provider 配置 → DataAgent 要的 ``(baseUrl, apiFormat)``。

    active 那条与 catalog 里的每一条都走这里，两边口径不会漂。
    """
    api_type = getattr(cfg, "api_type", None) or PROVIDER_API_TYPE.get(cfg.provider)
    # org key 与个人 Key 一律经 LLM Proxy 转发，使调用量被记录（区分 key_source）。
    skip_v1 = api_type in ("anthropic-messages", "google-generative-ai")
    base_url = f"{proxy_url}/{cfg.provider}" if skip_v1 else f"{proxy_url}/{cfg.provider}/v1"
    if compute_provider == "docker":
        base_url = _docker_rewrite_proxy_url(base_url)
    return base_url.rstrip("/"), _api_type_to_dataagent_api_format(api_type)


def _dataagent_models_of(cfg, org_keys: dict[str, OrgModelProvider]) -> list[dict]:
    """一个 provider 配置下可用的模型清单（组织默认排首位）。"""
    return (
        normalize_selected_models(cfg.provider, cfg.selected_models)
        or _org_allowed_models_as_selected(cfg, org_keys)
        or []
    )


def _build_dataagent_provider_intent(
    configs: list,
    *,
    wp_api_key: str,
    org_keys: dict[str, OrgModelProvider],
    use_external_proxy: bool,
    compute_provider: str | None = None,
) -> dict | None:
    """构造 DataAgent 的 provider 意图。

    与 qwenpaw/hermes 不同，**DataAgent 同时只有一个 active provider**
    （``providers.json`` 的 activeId），没有"多 provider 并存、按模型选路"的概念。
    因此顶层只描述默认那一个 —— 排序口径与 ``_build_qwenpaw_provider_payload``
    一致（is_default 优先），保证两个引擎在同一份配置下选出同一个供应商。

    ``catalog`` 是**会话级换模型**的依据：DataAgent 的 session API 不收模型参数，
    而不同供应商的 baseUrl / apiFormat 各不相同，bridge 光有一个模型名换不出来。
    所以平台把「模型名 → 端点」的全表一起写下去，bridge 按名字查表，为该模型单独落
    一条 provider 记录，再走 WS ``set_runtime_config`` 按会话生效
    （``provisioner.ts::resolveSessionRuntime``），不激活、也不必重启容器。
    """
    proxy_url = _resolve_proxy_url(use_external_proxy=use_external_proxy)
    assert proxy_url, "LLM_PROXY_URL must be set (checked at startup)"

    ordered = sorted(configs, key=lambda c: 0 if getattr(c, "is_default", False) else 1)

    catalog: list[dict] = []
    seen_models: set[str] = set()
    for cfg in ordered:
        base_url, api_format = _dataagent_provider_endpoint(
            cfg, proxy_url=proxy_url, compute_provider=compute_provider,
        )
        for model in _dataagent_models_of(cfg, org_keys):
            model_id = str(model.get("id") or "").strip()
            if not model_id or model_id in seen_models:
                continue
            seen_models.add(model_id)
            catalog.append({
                "model": model_id,
                "provider": cfg.provider,
                "baseUrl": base_url,
                "apiFormat": api_format,
                "presetId": "custom",
            })

    for cfg in ordered:
        models = _dataagent_models_of(cfg, org_keys)
        model_id = models[0]["id"] if models else ""
        if not model_id:
            # 没有可用模型的 provider 落到 DataAgent 会因 ModelMappingSchema 的
            # "Main model is required" 被拒；跳过它去看下一个候选。
            continue
        base_url, api_format = _dataagent_provider_endpoint(
            cfg, proxy_url=proxy_url, compute_provider=compute_provider,
        )

        return {
            # 这个名字是**跨语言契约**：bridge 靠它在 DataAgent 的 provider 列表里
            # 认领上次同步建的那条记录走更新（provider id 由引擎生成、平台指定不了）。
            # 改这里必须同步改 bridges/dataagent/src/provisioner.ts 的
            # MANAGED_PROVIDER_NAME，否则每次同步都会新建一条。
            "name": DATAAGENT_MANAGED_PROVIDER_NAME,
            "presetId": "custom",
            "baseUrl": base_url,
            "apiKey": wp_api_key,
            "apiFormat": api_format,
            # balanced 与 main/fast/powerful 一样是引擎 ModelMappingSchema 的必填项，
            # 少一个字段整条请求会被 zod 打回 400，provider 同步静默失败。
            "models": {
                "main": model_id,
                "fast": model_id,
                "balanced": model_id,
                "powerful": model_id,
            },
            "catalog": catalog,
        }
    return None


async def sync_dataagent_llm_config(
    instance: Instance,
    db: AsyncSession,
    *,
    restart_runtime_after_write: bool = True,
) -> None:
    """把平台的 LLM 配置写成 DataAgent 的 provider 意图文件。

    落地由容器内的 bridge 完成（它在启动时读这个文件、调 /api/providers），
    所以这里写完必须重启容器才生效——凭证加密存储决定了平台没有别的通路。

    意图里还带一份 ``catalog``（组织级全部可用模型），供 bridge 在会话切模型时按名字
    找到对应的 baseUrl / apiFormat 就地热切，不必重走「重写文件 + 重启容器」。
    """
    configs, org_keys = await _resolve_effective_llm_configs(instance, db)

    if not configs:
        logger.info("实例 %s 无 LLM 配置，跳过写入", instance.name)
        return

    cluster_result = await db.execute(
        select(Cluster).where(Cluster.id == instance.cluster_id, not_deleted(Cluster))
    )
    cluster = cluster_result.scalar_one_or_none()

    intent = _build_dataagent_provider_intent(
        configs,
        wp_api_key=instance_gateway_token.gateway_token(instance),
        org_keys=org_keys,
        use_external_proxy=bool(cluster and cluster.proxy_endpoint),
        compute_provider=instance.compute_provider,
    )
    if intent is None:
        raise AppException(
            code=50001,
            message="DataAgent 未生成任何可用的 Provider 配置，请检查模型选择",
            status_code=500,
        )

    async with remote_fs(instance, db) as fs:
        # 0600：这份文件里带着上游的 apiKey。它同时登记在
        # RuntimeSpec.secret_files 里，因而不进备份包——两件事配套，只做一件
        # 都留着口子（权限收紧了但备份带走明文，或者备份干净了但同容器里谁都能读）。
        await fs.write_text(
            DATAAGENT_PROVIDER_INTENT_REL,
            json.dumps(intent, indent=2, ensure_ascii=False),
            mode=0o600,
        )

    if restart_runtime_after_write:
        if getattr(instance, "llm_config_pending", False):
            instance.llm_config_pending = False
            await db.flush()
        adapter = get_config_adapter("dataagent")
        try:
            await adapter.restart(instance, db)
        except Exception as e:
            logger.warning("DataAgent LLM 配置写入后重启失败: %s", e, exc_info=True)

    logger.info(
        "已写入 DataAgent LLM 配置: instance=%s model=%s",
        instance.name, intent["models"]["main"],
    )


async def resync_working_plan_instances() -> None:
    """Working Plan Key 增删改后，把新的 provider 快照重下发给靠它跑的实例。

    实例的 provider 凭证是**落盘**的（qwenpaw 的 ``providers/custom/*.json`` +
    ``active_model.json``、hermes 的 config.yaml、openclaw 的 openclaw.json）。
    管理端改 ``system_llm_keys`` 只动数据库，落盘那份不会自己跟着变 —— 删掉一个
    供应商后，容器里的 ``active_model.json`` 仍指着它，agent 继续往
    ``/{provider}/v1/chat/completions`` 发请求，LLM Proxy 查不到对应的 Working
    Plan Key 直接 404，用户侧表现为每一轮对话都 run.error。

    只处理靠 Working Plan 吃饭的实例：自己配了 provider（instance_provider_configs）
    且都用个人 Key 的实例不受影响。客居实例跳过 —— 凭证是容器级的，由宿主统一
    维护（见 :func:`_write_qwenpaw_runtime_config`）。

    单个实例失败不影响其余：Pod 不可写时下层已经把 ``llm_config_pending`` 置起来，
    等下次重启走 pending 恢复路径。
    """
    from app.core.deps import async_session_factory
    from app.services.instance_carrier import is_guest

    async with async_session_factory() as db:
        rows = await db.execute(
            select(Instance).where(
                Instance.status == InstanceStatus.running,
                not_deleted(Instance),
            )
        )
        instances = [i for i in rows.scalars().all() if not is_guest(i)]

        personal_only: set[str] = set()
        if instances:
            ipc_rows = await db.execute(
                select(InstanceProviderConfig.instance_id, InstanceProviderConfig.key_source)
                .where(
                    InstanceProviderConfig.instance_id.in_([i.id for i in instances]),
                    not_deleted(InstanceProviderConfig),
                )
            )
            by_instance: dict[str, set[str]] = {}
            for inst_id, key_source in ipc_rows.all():
                by_instance.setdefault(inst_id, set()).add(key_source)
            # 有自己的 provider 配置、且一条都不用 org key —— 这类实例完全不碰
            # Working Plan，重下发对它们只是徒增一次容器重启。
            personal_only = {
                inst_id for inst_id, sources in by_instance.items() if "org" not in sources
            }

        targets = [i for i in instances if i.id not in personal_only]
        logger.info("Working Plan 变更：重下发 LLM 配置给 %d 个实例", len(targets))
        for instance in targets:
            try:
                await sync_runtime_llm_config(instance, db)
            except Exception as e:
                logger.warning(
                    "Working Plan 变更重下发失败（跳过该实例）: instance=%s error=%s",
                    instance.name, e,
                )


async def ensure_openclaw_gateway_config(instance: Instance, db: AsyncSession) -> None:
    """Ensure gateway.token and trustedProxies are in openclaw.json.

    Called after deployment succeeds to fix the case where the entrypoint
    skips config generation because the file already exists.
    """
    try:
        async with remote_fs(instance, db) as fs:
            try:
                existing = await _read_config_file(fs)
            except ValueError as e:
                logger.warning("ensure_gateway_config: 解析失败 %s", e)
                return
            if existing is None:
                existing = {}
            _ensure_gateway_config(existing, instance)
            await _write_config_file(fs, existing)
        logger.info("已注入 gateway 配置: instance=%s", instance.name)
    except Exception as e:
        logger.warning("注入 gateway 配置失败（非致命）: %s", e)


async def ensure_default_tools(instance: Instance, db: AsyncSession) -> None:
    """Ensure web_fetch and exec tools are in openclaw.json.

    Called after deployment succeeds and on startup to ensure all instances
    have access to these default tools.
    """
    try:
        async with remote_fs(instance, db) as fs:
            try:
                existing = await _read_config_file(fs)
            except ValueError as e:
                logger.warning("ensure_default_tools: 解析失败 %s", e)
                return
            if existing is None:
                existing = {}

            tools = existing.setdefault("tools", {})

            # Ensure exec security config
            exec_cfg = tools.setdefault("exec", {})
            if "security" not in exec_cfg:
                exec_cfg["security"] = "full"
            if "ask" not in exec_cfg:
                exec_cfg["ask"] = "off"

            # Ensure web_fetch and exec are in allow list
            allow = tools.setdefault("allow", [])
            for tool_name in ("web_fetch", "exec"):
                if tool_name not in allow:
                    allow.append(tool_name)

            await _write_config_file(fs, existing)
        logger.info("已注入默认工具配置: instance=%s", instance.name)
    except Exception as e:
        logger.warning("注入默认工具配置失败（非致命）: %s", e)


CHANNEL_PLUGIN_DIR = "channel-staffos"
PLUGIN_FILES = [
    "index.ts",
    "package.json",
    "openclaw.plugin.json",
    # 编译产物 — openclaw 当前版本 plugin loader 要求 dist/index.{cjs,js,mjs}
    # 才会真正加载 plugin；缺失会导致 channel 与所有 tool 注册失败
    "dist/index.cjs",
    "src/channel.ts",
    "src/runtime.ts",
    "src/types.ts",
    "src/tunnel-client.ts",
    "src/tools.ts",
]


def _find_repo_root() -> Path:
    """Find repo root by walking up from this file, looking for features.yaml."""
    for parent in Path(__file__).resolve().parents:
        if (parent / "features.yaml").exists():
            return parent
    return Path(__file__).resolve().parents[3]  # fallback


def _get_plugin_source_dir() -> Path:
    """Locate the channel plugin source directory relative to project root."""
    candidates = [
        _find_repo_root() / "plugins" / CHANNEL_PLUGIN_DIR,
        Path("/app") / CHANNEL_PLUGIN_DIR,
    ]
    for p in candidates:
        if p.exists() and (p / "index.ts").exists():
            return p
    raise FileNotFoundError(
        f"Channel plugin source not found. Checked: {[str(c) for c in candidates]}"
    )


async def _deploy_plugin_files_generic(
    fs: RemoteFS, source_dir: Path, spec: ChannelPluginSpec,
) -> None:
    """Copy channel plugin files to the Pod and write a content hash marker.

    给每个文件按其 rel_path 的父目录建子目录（覆盖 src/ / dist/ 等任意层级），
    再写入文本内容。dist/ 下是 esbuild 编译产物，openclaw 当前 plugin loader
    会优先加载 dist/index.{cjs,js,mjs}，没有时整个 plugin 注册失败。
    """
    target_base = f".openclaw/extensions/{spec.dir_name}"
    written_dirs: set[str] = set()

    for rel_path in spec.file_list:
        src = source_dir / rel_path
        if not src.exists():
            continue
        parent = "/".join(rel_path.split("/")[:-1])
        if parent and parent not in written_dirs:
            await fs.mkdir(f"{target_base}/{parent}")
            written_dirs.add(parent)
        await fs.write_text(
            f"{target_base}/{rel_path}",
            src.read_text(encoding="utf-8"),
        )

    content_hash = _get_plugin_hash(spec.plugin_id)
    if content_hash:
        await fs.write_text(f"{target_base}/.plugin-hash", content_hash)


async def _deploy_plugin_files(fs: RemoteFS, plugin_source: Path) -> None:
    """Copy staffos channel plugin files (backward-compat wrapper)."""
    await _deploy_plugin_files_generic(
        fs, plugin_source, CHANNEL_PLUGIN_REGISTRY["staffos"],
    )


def _docker_rewrite_url(url: str) -> str:
    """Docker 容器内 localhost/127.0.0.1 指向容器自身，替换为 host.docker.internal。"""
    return re.sub(
        r"(https?://|wss?://)(localhost|127\.0\.0\.1)(:\d+)?",
        r"\1host.docker.internal\3",
        url,
    )


def _make_account_entry(instance: Instance, workspace_id: str) -> dict:
    """Build a single staffos account entry for a workspace."""
    api_url = settings.AGENT_API_BASE_URL
    if instance.compute_provider == "docker":
        api_url = _docker_rewrite_url(api_url)
    elif instance.compute_provider == "k8s":
        parsed = _urlparse(api_url)
        if parsed.hostname in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
            raise BadRequestError(
                message="AGENT_API_BASE_URL 当前为 localhost，K8s 实例无法回连。",
                message_key="errors.deploy.localhost_not_reachable",
            )
    _env = json.loads(instance.env_vars or "{}")
    return {
        "enabled": True,
        "apiUrl": api_url,
        "workspaceId": workspace_id,
        "instanceId": instance.id,
        "apiToken": _env.get("GATEWAY_TOKEN") or _env.get("OPENCLAW_GATEWAY_TOKEN", ""),
    }


def _inject_workspace_agnostic_channel_config(
    config: dict, instance: Instance,
) -> None:
    """注入 staffos 通道的「与工作区无关」部分。

    在实例刚创建、尚未加入任何工作区时即可调用：
    - plugin 加载路径 / enabled 标志
    - tunnelUrl
    - tools.allow（含 staffos_knowledge 等）
    - chatCompletions 网关端点
    - skills 加载目录
    - default account（workspaceId 暂留空，apiToken/apiUrl 已就绪）

    workspace 相关的 account 由 _inject_workspace_account_entry 追加。
    """
    if "channels" not in config:
        config["channels"] = {}
    ch = config["channels"].setdefault("staffos", {})
    if settings.TUNNEL_BASE_URL:
        tunnel_url = settings.TUNNEL_BASE_URL
        if instance.compute_provider == "docker":
            tunnel_url = _docker_rewrite_url(tunnel_url)
        ch["tunnelUrl"] = tunnel_url

    # 默认 account：apiToken/apiUrl 来自实例本身，与工作区无关；
    # workspaceId 留空意味着需要 workspace 上下文的工具（如黑板工具）会失败，
    # 但 staffos_knowledge 等工作区无关工具可正常使用。
    accounts = ch.setdefault("accounts", {})
    if "default" not in accounts:
        accounts["default"] = _make_account_entry(instance, workspace_id="")

    plugins = config.setdefault("plugins", {})
    load = plugins.setdefault("load", {})
    paths = load.setdefault("paths", [])
    old_relative = f".openclaw/extensions/{CHANNEL_PLUGIN_DIR}"
    if old_relative in paths:
        paths.remove(old_relative)
    plugin_path = f"/root/.openclaw/extensions/{CHANNEL_PLUGIN_DIR}"
    if plugin_path not in paths:
        paths.append(plugin_path)

    entries = plugins.setdefault("entries", {})
    entries["staffos"] = {"enabled": True}

    gw = config.setdefault("gateway", {})
    http_cfg = gw.setdefault("http", {})
    endpoints = http_cfg.setdefault("endpoints", {})
    endpoints["chatCompletions"] = {"enabled": True}

    tools_cfg = config.setdefault("tools", {})
    allow = tools_cfg.setdefault("allow", [])
    for tool_name in STAFFOS_TOOL_NAMES:
        if tool_name not in allow:
            allow.append(tool_name)

    skills = config.setdefault("skills", {})
    s_load = skills.setdefault("load", {})
    extra_dirs = s_load.setdefault("extraDirs", [])
    skills_dir = "/root/.openclaw/skills"
    if skills_dir not in extra_dirs:
        extra_dirs.append(skills_dir)


def _inject_workspace_account_entry(
    config: dict, instance: Instance, workspace_id: str,
) -> None:
    """追加单个工作区的 account 条目；同时把 default 指向该工作区，
    便于尚未指定 sessionWorkspaceId 的工具调用回退。
    """
    ch = config.setdefault("channels", {}).setdefault("staffos", {})
    accounts = ch.setdefault("accounts", {})
    entry = _make_account_entry(instance, workspace_id)
    accounts[workspace_id] = entry
    accounts["default"] = entry


def _inject_channel_config(
    config: dict,
    instance: Instance,
    workspace_id: str,
) -> None:
    """Inject staffos channel config and plugin load path into openclaw.json.

    Preserves existing accounts; adds or updates the given workspace_id account.
    Backward-compatible wrapper：先注入与工作区无关部分，再叠加 workspace account。
    """
    _inject_workspace_agnostic_channel_config(config, instance)
    _inject_workspace_account_entry(config, instance, workspace_id)


async def deploy_staffos_channel_plugin(
    instance: Instance, db: AsyncSession, workspace_id: str,
) -> None:
    """Deploy the staffos channel plugin to an OpenClaw instance via NFS.

    1. Copy plugin source files to .openclaw/extensions/
    2. Inject channel config + plugin load path into openclaw.json
    3. Ensure chatCompletions is enabled in gateway config
    """
    plugin_source = _get_plugin_source_dir()

    async with remote_fs(instance, db) as fs:
        await _deploy_plugin_files(fs, plugin_source)

        try:
            existing = await _read_config_file(fs)
        except ValueError as e:
            logger.error("deploy_channel_plugin: openclaw.json 解析失败: %s", e)
            raise

        if existing is None:
            existing = {}

        _inject_channel_config(existing, instance, workspace_id)
        _ensure_gateway_config(existing, instance)
        await _write_config_file(fs, existing)

    logger.info(
        "已部署 staffos channel plugin: instance=%s workspace=%s",
        instance.name, workspace_id,
    )


async def ensure_staffos_channel_plugin(
    instance: Instance, db: AsyncSession,
) -> None:
    """实例创建时调用：把 staffos channel plugin 当作默认通道下发。

    与 deploy_staffos_channel_plugin 的区别：
    - 不接受 workspace_id，只下发与工作区无关的内容
    - default account 用空 workspaceId 占位，apiToken/apiUrl 已可用
    - 加入工作区时再由 add_workspace_channel_account 追加 workspace account

    这样 AI 员工部署成功后即可直接访问 openclaw 原生 gateway 前端使用
    staffos_knowledge 等不依赖工作区上下文的工具。
    """
    try:
        plugin_source = _get_plugin_source_dir()
    except FileNotFoundError as e:
        logger.warning("ensure_staffos_channel_plugin: 插件源未找到，跳过: %s", e)
        return

    try:
        async with remote_fs(instance, db) as fs:
            await _deploy_plugin_files(fs, plugin_source)

            try:
                existing = await _read_config_file(fs)
            except ValueError as e:
                logger.warning(
                    "ensure_staffos_channel_plugin: openclaw.json 解析失败: %s", e,
                )
                return

            if existing is None:
                existing = {}

            _inject_workspace_agnostic_channel_config(existing, instance)

            # 恢复该实例已加入的各工作区 account 条目。
            # ensure_* 在重新部署 / 启动同步等场景会被调用并整体重写 openclaw.json，
            # 若仅注入与工作区无关的占位 default（workspaceId 为空），channel plugin
            # 的 isConfigured 判定为 false，openclaw 不会启动 tunnel，已加入办公室的
            # AI 员工将永久处于离线状态。以 DB 中的 WorkspaceAgent 为准重建账户。
            from app.models.workspace_agent import WorkspaceAgent
            ws_result = await db.execute(
                select(WorkspaceAgent.workspace_id).where(
                    WorkspaceAgent.instance_id == instance.id,
                    WorkspaceAgent.deleted_at.is_(None),
                ).order_by(WorkspaceAgent.created_at.asc())
            )
            for ws_id in [r[0] for r in ws_result.all()]:
                _inject_workspace_account_entry(existing, instance, ws_id)

            _ensure_gateway_config(existing, instance)
            await _write_config_file(fs, existing)

        logger.info(
            "已下发默认 staffos channel plugin: instance=%s", instance.name,
        )
    except Exception as e:
        logger.warning(
            "ensure_staffos_channel_plugin 失败（非致命）: instance=%s err=%s",
            instance.name, e,
        )


async def add_workspace_channel_account(
    instance: Instance, db: AsyncSession, workspace_id: str,
) -> None:
    """Add a workspace's account to staffos channel config without overwriting existing."""
    async with remote_fs(instance, db) as fs:
        try:
            existing = await _read_config_file(fs)
        except ValueError as e:
            logger.error("add_workspace_channel_account: openclaw.json 解析失败: %s", e)
            raise
        if existing is None:
            existing = {}

        ch = existing.setdefault("channels", {}).setdefault("staffos", {})
        accounts = ch.setdefault("accounts", {})
        entry = _make_account_entry(instance, workspace_id)
        accounts[workspace_id] = entry
        accounts["default"] = entry

        tools_cfg = existing.setdefault("tools", {})
        allow = tools_cfg.setdefault("allow", [])
        for tool_name in STAFFOS_TOOL_NAMES:
            if tool_name not in allow:
                allow.append(tool_name)

        _ensure_gateway_config(existing, instance)
        await _write_config_file(fs, existing)

    logger.info(
        "已添加 workspace channel account: instance=%s workspace=%s",
        instance.name, workspace_id,
    )


async def remove_workspace_channel_account(
    instance: Instance, db: AsyncSession, workspace_id: str,
) -> None:
    """Remove a workspace's account from staffos channel config."""
    try:
        async with remote_fs(instance, db) as fs:
            try:
                existing = await _read_config_file(fs)
            except ValueError:
                return
            if existing is None:
                return

            channels = existing.get("channels", {})
            ch = channels.get("staffos", {})
            accounts = ch.get("accounts", {})
            accounts.pop(workspace_id, None)
            default_acct = accounts.get("default")
            if isinstance(default_acct, dict) and default_acct.get("workspaceId") == workspace_id:
                remaining = [v for k, v in accounts.items()
                             if k != "default" and isinstance(v, dict)]
                if remaining:
                    accounts["default"] = dict(remaining[0])
                else:
                    accounts.pop("default", None)
            ws_accounts = [k for k in accounts if k != "default"]
            if not ws_accounts:
                channels.pop("staffos", None)
                paths = existing.get("plugins", {}).get("load", {}).get("paths", [])
                for p in (f"/root/.openclaw/extensions/{CHANNEL_PLUGIN_DIR}",
                          f".openclaw/extensions/{CHANNEL_PLUGIN_DIR}"):
                    if p in paths:
                        paths.remove(p)
                existing.get("plugins", {}).get("entries", {}).pop("staffos", None)

            await _write_config_file(fs, existing)
        logger.info(
            "已移除 workspace channel account: instance=%s workspace=%s",
            instance.name, workspace_id,
        )
    except Exception as e:
        logger.warning("移除 workspace channel account 失败（非致命）: %s", e)


async def remove_staffos_channel_plugin(
    instance: Instance, db: AsyncSession,
) -> None:
    """Remove staffos channel config from openclaw.json when agent leaves workspace."""
    try:
        async with remote_fs(instance, db) as fs:
            try:
                existing = await _read_config_file(fs)
            except ValueError:
                return
            if existing is None:
                return

            channels = existing.get("channels", {})
            channels.pop("staffos", None)

            paths = existing.get("plugins", {}).get("load", {}).get("paths", [])
            for p in (f"/root/.openclaw/extensions/{CHANNEL_PLUGIN_DIR}",
                      f".openclaw/extensions/{CHANNEL_PLUGIN_DIR}"):
                if p in paths:
                    paths.remove(p)

            existing.get("plugins", {}).get("entries", {}).pop("staffos", None)

            await _write_config_file(fs, existing)
        logger.info("已移除 staffos channel 配置: instance=%s", instance.name)
    except Exception as e:
        logger.warning("移除 channel 配置失败（非致命）: %s", e)


# ── Learning Channel Plugin ──────────────────────

LEARNING_PLUGIN_DIR = "channel-learning"
LEARNING_PLUGIN_FILES = [
    "index.ts",
    "package.json",
    "openclaw.plugin.json",
    "dist/index.cjs",
    "src/channel.ts",
    "src/runtime.ts",
    "src/types.ts",
]


def _get_learning_plugin_source_dir() -> Path:
    candidates = [
        _find_repo_root() / "plugins" / LEARNING_PLUGIN_DIR,
        Path("/app") / LEARNING_PLUGIN_DIR,
    ]
    for p in candidates:
        if p.exists() and (p / "index.ts").exists():
            return p
    raise FileNotFoundError(
        f"Learning plugin source not found. Checked: {[str(c) for c in candidates]}"
    )


async def _deploy_learning_plugin_files(fs: RemoteFS, plugin_source: Path) -> None:
    """Copy learning channel plugin files (backward-compat wrapper)."""
    await _deploy_plugin_files_generic(
        fs, plugin_source, CHANNEL_PLUGIN_REGISTRY["learning"],
    )


def _inject_learning_channel_config(
    config: dict,
    instance: Instance,
) -> None:
    if "channels" not in config:
        config["channels"] = {}

    callback_base = get_staffos_webhook_base_url()

    config["channels"]["learning"] = {
        "accounts": {
            "default": {
                "enabled": True,
                "callbackBaseUrl": callback_base,
                "instanceId": instance.id,
            }
        }
    }

    plugins = config.setdefault("plugins", {})
    load = plugins.setdefault("load", {})
    paths = load.setdefault("paths", [])
    old_relative = f".openclaw/extensions/{LEARNING_PLUGIN_DIR}"
    if old_relative in paths:
        paths.remove(old_relative)
    plugin_path = f"/root/.openclaw/extensions/{LEARNING_PLUGIN_DIR}"
    if plugin_path not in paths:
        paths.append(plugin_path)

    entries = plugins.setdefault("entries", {})
    entries["learning"] = {"enabled": True}


async def deploy_learning_channel_plugin(
    instance: Instance, db: AsyncSession,
) -> None:
    try:
        plugin_source = _get_learning_plugin_source_dir()
    except FileNotFoundError:
        logger.warning("Learning plugin source not found, skipping deployment")
        return

    async with remote_fs(instance, db) as fs:
        await _deploy_learning_plugin_files(fs, plugin_source)

        try:
            existing = await _read_config_file(fs)
        except ValueError as e:
            logger.error("deploy_learning_plugin: openclaw.json parse error: %s", e)
            raise

        if existing is None:
            existing = {}

        _inject_learning_channel_config(existing, instance)
        await _write_config_file(fs, existing)

    logger.info("已部署 learning channel plugin: instance=%s", instance.name)


# ── DingTalk Channel Plugin ──────────────────────

DINGTALK_PLUGIN_DIR = "channel-dingtalk"
DINGTALK_PLUGIN_FILES = [
    "index.ts",
    "package.json",
    "openclaw.plugin.json",
    "dist/index.cjs",
    "src/channel.ts",
    "src/runtime.ts",
    "src/types.ts",
    "src/stream.ts",
    "src/send.ts",
]


def _get_dingtalk_plugin_source_dir() -> Path:
    candidates = [
        _find_repo_root() / "plugins" / DINGTALK_PLUGIN_DIR,
        Path("/app") / DINGTALK_PLUGIN_DIR,
    ]
    for p in candidates:
        if p.exists() and (p / "index.ts").exists():
            return p
    raise FileNotFoundError(
        f"DingTalk plugin source not found. Checked: {[str(c) for c in candidates]}"
    )


async def _deploy_dingtalk_plugin_files(fs: RemoteFS, plugin_source: Path) -> None:
    """Copy dingtalk channel plugin files (backward-compat wrapper)."""
    await _deploy_plugin_files_generic(
        fs, plugin_source, CHANNEL_PLUGIN_REGISTRY["dingtalk"],
    )


def _inject_dingtalk_plugin_path(config: dict) -> None:
    plugins = config.setdefault("plugins", {})
    load = plugins.setdefault("load", {})
    paths = load.setdefault("paths", [])
    old_relative = f".openclaw/extensions/{DINGTALK_PLUGIN_DIR}"
    if old_relative in paths:
        paths.remove(old_relative)
    plugin_path = f"/root/.openclaw/extensions/{DINGTALK_PLUGIN_DIR}"
    if plugin_path not in paths:
        paths.append(plugin_path)

    entries = plugins.setdefault("entries", {})
    entries["dingtalk"] = {"enabled": True}


async def deploy_dingtalk_channel_plugin(
    instance: Instance, db: AsyncSession,
) -> None:
    try:
        plugin_source = _get_dingtalk_plugin_source_dir()
    except FileNotFoundError:
        logger.warning("DingTalk plugin source not found, skipping deployment")
        return

    async with remote_fs(instance, db) as fs:
        await _deploy_dingtalk_plugin_files(fs, plugin_source)

        try:
            existing = await _read_config_file(fs)
        except ValueError as e:
            logger.error("deploy_dingtalk_plugin: openclaw.json parse error: %s", e)
            raise

        if existing is None:
            existing = {}

        _inject_dingtalk_plugin_path(existing)
        await _write_config_file(fs, existing)

    logger.info("已部署 dingtalk channel plugin: instance=%s", instance.name)


# ── Channel Plugin Registry & Auto-Sync ──────────────────────


@dataclass(frozen=True)
class ChannelPluginSpec:
    plugin_id: str
    dir_name: str
    file_list: tuple[str, ...]
    min_openclaw_version: tuple[int, ...]


CHANNEL_PLUGIN_REGISTRY: dict[str, ChannelPluginSpec] = {
    "staffos": ChannelPluginSpec(
        plugin_id="staffos",
        dir_name=CHANNEL_PLUGIN_DIR,
        file_list=tuple(PLUGIN_FILES),
        min_openclaw_version=(2026, 1, 0),
    ),
    "learning": ChannelPluginSpec(
        plugin_id="learning",
        dir_name=LEARNING_PLUGIN_DIR,
        file_list=tuple(LEARNING_PLUGIN_FILES),
        min_openclaw_version=(2026, 1, 0),
    ),
    "dingtalk": ChannelPluginSpec(
        plugin_id="dingtalk",
        dir_name=DINGTALK_PLUGIN_DIR,
        file_list=tuple(DINGTALK_PLUGIN_FILES),
        min_openclaw_version=(2026, 1, 0),
    ),
}


def _find_plugin_source_dir(dir_name: str) -> Path | None:
    """Locate a channel plugin source directory. Returns None if not found."""
    candidates = [
        _find_repo_root() / "plugins" / dir_name,
        Path("/app") / dir_name,
    ]
    for p in candidates:
        if p.exists() and (p / "index.ts").exists():
            return p
    return None


@cache
def _get_plugin_hash(plugin_id: str) -> str | None:
    """Compute content hash for a channel plugin (lazy, cached).

    Returns 16-char hex digest, or None if source dir not found.
    """
    spec = CHANNEL_PLUGIN_REGISTRY.get(plugin_id)
    if not spec:
        return None
    source_dir = _find_plugin_source_dir(spec.dir_name)
    if source_dir is None:
        return None
    h = hashlib.sha256()
    for rel_path in sorted(spec.file_list):
        src = source_dir / rel_path
        if src.exists():
            h.update(rel_path.encode())
            h.update(src.read_bytes())
    return h.hexdigest()[:16]


def _parse_version(version_str: str) -> tuple[int, ...]:
    """Parse '2026.4.8' or 'v2026.4.8' into a comparable tuple.

    Returns (0,) on parse failure — treated as "unknown, allow sync".
    """
    if not version_str:
        return (0,)
    cleaned = version_str.lstrip("v")
    try:
        return tuple(int(x) for x in cleaned.split("."))
    except (ValueError, TypeError):
        return (0,)


async def _check_plugin_stale(
    fs: RemoteFS, spec: ChannelPluginSpec,
) -> bool | None:
    """Check if a deployed plugin needs updating.

    Returns:
        True  - plugin is deployed but hash mismatches (stale)
        False - plugin is deployed and hash matches (up-to-date)
        None  - plugin is not deployed on this instance
    """
    target_base = f".openclaw/extensions/{spec.dir_name}"
    expected_hash = _get_plugin_hash(spec.plugin_id)
    if expected_hash is None:
        return None

    try:
        remote_hash = (await fs.read_text(f"{target_base}/.plugin-hash")).strip()
        return remote_hash != expected_hash
    except Exception:
        pass

    try:
        await fs.read_text(f"{target_base}/index.ts")
        return True
    except Exception:
        return None


async def _sync_stale_plugins(
    fs: RemoteFS, instance: Instance,
) -> list[str]:
    """Check all registered plugins and re-deploy stale ones.

    Respects the version guard: skips sync if the instance's OpenClaw version
    is lower than the plugin's min_openclaw_version.

    Returns list of plugin_ids that were actually updated.
    """
    instance_version = _parse_version(instance.image_version)
    updated: list[str] = []

    for plugin_id, spec in CHANNEL_PLUGIN_REGISTRY.items():
        if _get_plugin_hash(plugin_id) is None:
            continue

        stale = await _check_plugin_stale(fs, spec)
        if stale is None or stale is False:
            continue

        if instance_version >= spec.min_openclaw_version:
            source_dir = _find_plugin_source_dir(spec.dir_name)
            if source_dir is None:
                continue
            await _deploy_plugin_files_generic(fs, source_dir, spec)
            updated.append(plugin_id)
            logger.info(
                "Plugin %s 已同步: instance=%s", plugin_id, instance.name,
            )
        else:
            logger.warning(
                "Plugin %s 要求 OpenClaw >= %s，实例 %s 运行 %s，跳过同步",
                plugin_id,
                ".".join(str(x) for x in spec.min_openclaw_version),
                instance.name,
                instance.image_version,
            )

    return updated


async def restart_runtime(instance: Instance, db: AsyncSession) -> dict:
    """Restart runtime process (config is assumed to be already written by the caller).

    Strategy: try graceful SIGTERM first; if exec fails (pod crashed / not ready),
    fall back to Deployment rolling restart.
    Docker: delegate to DockerComputeProvider.restart_instance.

    When instance.llm_config_pending is True, runs runtime-specific recovery.
    OpenClaw keeps its FORCE_RECONFIG flow; Hermes waits for an exec-capable
    Pod, writes Hermes-native config from DB, then rolls the deployment.
    """
    adapter = _llm_config_adapter(instance)
    if adapter is not None:
        await adapter.before_restart(instance, db)

    if instance.compute_provider == "docker":
        return await _restart_runtime_docker(instance)

    k8s = await _get_k8s_client(instance, db)
    if k8s is None:
        return {"status": "error", "message": "集群不可用"}

    deploy_name = _k8s_name(instance)

    if instance.llm_config_pending:
        recovered = (
            None if adapter is None
            else await adapter.restart_with_pending_config(instance, db, k8s, deploy_name)
        )
        if recovered is not None:
            return recovered
        logger.warning(
            "runtime=%s 的 pending LLM 配置没有恢复流程: instance=%s",
            instance.runtime,
            instance.name,
        )
        return {"status": "error", "message": f"{instance.runtime} 暂不支持待应用 LLM 配置恢复"}

    restarted_via = "sigterm"

    pod_name = await _get_running_pod(k8s, instance)
    if pod_name:
        try:
            await k8s.exec_in_pod(
                instance.namespace, pod_name,
                ["kill", "-SIGTERM", "1"],
            )
            logger.info("已发送 SIGTERM 到实例 %s 的 PID 1", instance.name)
        except Exception as e:
            logger.warning(
                "exec kill 失败 (pod=%s)，降级为 Deployment 滚动重启: %s",
                pod_name, e,
            )
            await k8s.restart_deployment(instance.namespace, deploy_name)
            restarted_via = "rollout"
    else:
        logger.info("无运行中的 Pod，触发 Deployment 滚动重启: %s", deploy_name)
        await k8s.restart_deployment(instance.namespace, deploy_name)
        restarted_via = "rollout"

    result = await _poll_pod_ready(k8s, instance.namespace, deploy_name)
    if result:
        logger.info("实例 %s Runtime 重启完成 (via %s)", instance.name, restarted_via)
        return {"status": "ok", "message": "重启完成"}

    return {"status": "timeout", "message": "重启超时（60s），请检查实例状态"}


async def _poll_pod_ready(
    k8s: K8sClient, namespace: str, deploy_name: str, max_rounds: int = 30,
) -> bool:
    """Poll until a Running+Ready Pod appears. Returns True on success."""
    for _ in range(max_rounds):
        await asyncio.sleep(2)
        pods = await k8s.list_pods(namespace, f"app.kubernetes.io/name={deploy_name}")
        for p in pods:
            if p["phase"] == "Running" and all(
                c.get("ready", False) for c in p.get("containers", [])
            ):
                return True
    return False


async def _sync_openclaw_plugins_before_restart(
    instance: Instance, db: AsyncSession,
) -> None:
    """OpenClaw 专属的重启前置：把过期的插件文件同步一遍。

    同步失败不阻断重启——插件旧一版还能跑，起不来才是真问题。
    """
    try:
        async with remote_fs(instance, db) as fs:
            updated = await _sync_stale_plugins(fs, instance)
            if updated:
                logger.info(
                    "restart_runtime: 已同步 plugin %s: instance=%s",
                    updated, instance.name,
                )
    except Exception as e:
        logger.warning(
            "restart_runtime: plugin 同步失败（不阻断重启）: instance=%s error=%s",
            instance.name, e,
        )


async def _restart_with_openclaw_force_reconfig(
    instance: Instance, db: AsyncSession, k8s: K8sClient, deploy_name: str,
) -> dict:
    """Recovery path: Pod crashed due to bad config on PVC.

    Phase 1: FORCE_RECONFIG env → rolling restart → Pod starts with clean template config
    Phase 2: sync_openclaw_llm_config writes correct config from DB
    Phase 3: remove FORCE_RECONFIG env → second rolling restart → Pod reads correct config
    Phase 4: clear llm_config_pending
    """
    ns = instance.namespace
    container_name = deploy_name

    logger.info(
        "force-reconfig 恢复流程开始: instance=%s deploy=%s",
        instance.name, deploy_name,
    )

    # Phase 1: inject FORCE_RECONFIG and trigger rolling restart
    await k8s.set_deployment_env(ns, deploy_name, container_name, "OPENCLAW_FORCE_RECONFIG", "true")
    logger.info("Phase 1: 已注入 OPENCLAW_FORCE_RECONFIG=true，等待 Pod Running")

    if not await _poll_pod_ready(k8s, ns, deploy_name):
        logger.error("force-reconfig Phase 1 超时: Pod 未恢复 Running")
        return {"status": "timeout", "message": "配置恢复超时（Phase 1: Pod 未启动），请检查实例状态"}

    # Phase 2: write correct LLM config from DB to Pod
    logger.info("Phase 2: Pod Running，开始写入正确的 LLM 配置")
    try:
        await sync_openclaw_llm_config(instance, db)
    except Exception as e:
        logger.error("force-reconfig Phase 2 exec 写入失败: %s", e)
        return {"status": "error", "message": f"配置恢复失败（Phase 2: 写入失败）: {e}"}

    # Phase 3: remove FORCE_RECONFIG → triggers second rolling restart with correct config
    logger.info("Phase 3: 移除 OPENCLAW_FORCE_RECONFIG，触发第二次滚动重启")
    await k8s.remove_deployment_env(ns, deploy_name, container_name, "OPENCLAW_FORCE_RECONFIG")

    if not await _poll_pod_ready(k8s, ns, deploy_name):
        logger.error("force-reconfig Phase 3 超时: 第二次 restart 后 Pod 未就绪")
        return {"status": "timeout", "message": "配置恢复超时（Phase 3: 重启未完成），请检查实例状态"}

    # Phase 4: clear pending flag
    instance.llm_config_pending = False
    await db.commit()
    logger.info("force-reconfig 恢复完成: instance=%s", instance.name)
    return {"status": "ok", "message": "配置已恢复并重启完成"}


async def _restart_hermes_with_pending_config(
    instance: Instance, db: AsyncSession, k8s: K8sClient, deploy_name: str,
) -> dict:
    """Recovery path for Hermes pending LLM config.

    Hermes does not understand OPENCLAW_FORCE_RECONFIG.  Instead, make sure a
    container is available for exec, write the Hermes-native config without
    recursively restarting, then roll the deployment once the pending flag is
    cleared.
    """
    ns = instance.namespace
    logger.info(
        "Hermes pending LLM 配置恢复开始: instance=%s deploy=%s",
        instance.name,
        deploy_name,
    )

    await k8s.restart_deployment(ns, deploy_name)

    last_mount_error: NFSMountError | None = None
    for attempt in range(1, 31):
        try:
            await sync_hermes_llm_config(
                instance,
                db,
                restart_runtime_after_write=False,
            )
            last_mount_error = None
            break
        except NFSMountError as e:
            last_mount_error = e
            logger.info(
                "Hermes pending LLM 配置恢复等待 Pod 可写: instance=%s attempt=%d error=%s",
                instance.name,
                attempt,
                e,
            )
            if attempt < 30:
                await asyncio.sleep(2)
        except Exception as e:
            logger.error("Hermes pending LLM 配置写入失败: %s", e, exc_info=True)
            return {"status": "error", "message": f"Hermes 配置恢复失败（写入失败）: {e}"}

    if last_mount_error is not None:
        return {
            "status": "timeout",
            "message": f"Hermes 配置恢复超时（Pod 不可写）: {last_mount_error}",
        }

    instance.llm_config_pending = False
    await db.commit()

    logger.info("Hermes pending LLM 配置已写入，触发滚动重启: instance=%s", instance.name)
    await k8s.restart_deployment(ns, deploy_name)

    if not await _poll_pod_ready(k8s, ns, deploy_name):
        logger.error("Hermes pending LLM 配置恢复超时: restart 后 Pod 未就绪")
        return {"status": "timeout", "message": "Hermes 配置已写入，但重启未完成，请检查实例状态"}

    logger.info("Hermes pending LLM 配置恢复完成: instance=%s", instance.name)
    return {"status": "ok", "message": "配置已恢复并重启完成"}


async def _restart_qwenpaw_with_pending_config(
    instance: Instance, db: AsyncSession, k8s: K8sClient, deploy_name: str,
) -> dict:
    """Recovery path for QwenPaw pending LLM config.

    Same shape as the Hermes recovery: roll the deployment to get a writable
    container, retry the native config write, then roll once more after the
    pending flag is cleared.
    """
    ns = instance.namespace
    logger.info(
        "QwenPaw pending LLM 配置恢复开始: instance=%s deploy=%s",
        instance.name,
        deploy_name,
    )

    await k8s.restart_deployment(ns, deploy_name)

    last_mount_error: NFSMountError | None = None
    for attempt in range(1, 31):
        try:
            await sync_qwenpaw_llm_config(
                instance,
                db,
                restart_runtime_after_write=False,
            )
            last_mount_error = None
            break
        except NFSMountError as e:
            last_mount_error = e
            logger.info(
                "QwenPaw pending LLM 配置恢复等待 Pod 可写: instance=%s attempt=%d error=%s",
                instance.name,
                attempt,
                e,
            )
            if attempt < 30:
                await asyncio.sleep(2)
        except Exception as e:
            logger.error("QwenPaw pending LLM 配置写入失败: %s", e, exc_info=True)
            return {"status": "error", "message": f"QwenPaw 配置恢复失败（写入失败）: {e}"}

    if last_mount_error is not None:
        return {
            "status": "timeout",
            "message": f"QwenPaw 配置恢复超时（Pod 不可写）: {last_mount_error}",
        }

    instance.llm_config_pending = False
    await db.commit()

    logger.info("QwenPaw pending LLM 配置已写入，触发滚动重启: instance=%s", instance.name)
    await k8s.restart_deployment(ns, deploy_name)

    if not await _poll_pod_ready(k8s, ns, deploy_name):
        logger.error("QwenPaw pending LLM 配置恢复超时: restart 后 Pod 未就绪")
        return {"status": "timeout", "message": "QwenPaw 配置已写入，但重启未完成，请检查实例状态"}

    logger.info("QwenPaw pending LLM 配置恢复完成: instance=%s", instance.name)
    return {"status": "ok", "message": "配置已恢复并重启完成"}


async def _restart_runtime_docker(instance: Instance) -> dict:
    """Restart a runtime Docker container."""
    from app.services.instance_service import _build_docker_handle, _get_docker_provider
    try:
        provider = _get_docker_provider()
        handle = _build_docker_handle(instance)
        await provider.restart_instance(handle)
        logger.info("Docker 实例 %s Runtime 重启完成", instance.name)
        return {"status": "ok", "message": "重启完成"}
    except Exception as e:
        logger.error("Docker 实例 %s 重启失败: %s", instance.name, e)
        return {"status": "error", "message": f"Docker 重启失败: {e}"}


async def repair_channel_account_urls(db: AsyncSession) -> dict:
    """Repair channel accounts: fix apiUrl, workspaceId, sync plugin files.

    For each active instance in any workspace:
    1. Query WorkspaceAgent to get all workspace memberships
    2. Ensure each workspace has a correct account entry
    3. Set 'default' to the most recently joined workspace
    4. Fix apiUrl across all accounts
    5. Re-deploy plugin source files (tools.ts factory mode etc.)
    """
    from app.models.workspace_agent import WorkspaceAgent

    wa_result = await db.execute(
        select(WorkspaceAgent.instance_id)
        .where(WorkspaceAgent.deleted_at.is_(None))
        .distinct()
    )
    instance_ids = [r.instance_id for r in wa_result.all()]

    if not instance_ids:
        return {"repaired": [], "skipped": [], "failed": []}

    inst_result = await db.execute(
        select(Instance).where(
            Instance.id.in_(instance_ids),
            Instance.deleted_at.is_(None),
        )
    )
    instances = list(inst_result.scalars().all())

    new_api_url = settings.AGENT_API_BASE_URL
    repaired = []
    skipped = []
    failed = []

    for inst in instances:
        # 修的是 staffos 渠道账号的 URL，没有渠道插件就没有可修的东西
        if not _llm_spec(inst.runtime).supports_channel_plugins:
            skipped.append({"id": inst.id, "name": inst.name, "reason": f"runtime={inst.runtime}"})
            continue
        try:
            ws_result = await db.execute(
                select(WorkspaceAgent.workspace_id)
                .where(
                    WorkspaceAgent.instance_id == inst.id,
                    WorkspaceAgent.deleted_at.is_(None),
                )
                .order_by(WorkspaceAgent.created_at.desc())
            )
            workspace_ids = [r.workspace_id for r in ws_result.all()]

            if not workspace_ids:
                skipped.append({"id": inst.id, "name": inst.name, "reason": "no workspace_agent"})
                continue

            async with remote_fs(inst, db) as fs:
                await _sync_stale_plugins(fs, inst)

                try:
                    config = await _read_config_file(fs)
                except ValueError as e:
                    failed.append({"id": inst.id, "name": inst.name, "error": f"parse: {e}"})
                    continue
                if config is None:
                    config = {}

                ch = config.setdefault("channels", {}).setdefault("staffos", {})
                accounts = ch.setdefault("accounts", {})

                changed = False

                for ws_id in workspace_ids:
                    correct = _make_account_entry(inst, ws_id)
                    existing = accounts.get(ws_id)
                    if not isinstance(existing, dict) or existing != correct:
                        accounts[ws_id] = correct
                        changed = True

                primary_entry = _make_account_entry(inst, workspace_ids[0])
                cur_default = accounts.get("default")
                if not isinstance(cur_default, dict) or cur_default != primary_entry:
                    accounts["default"] = primary_entry
                    changed = True

                for _key, acct in list(accounts.items()):
                    if isinstance(acct, dict) and acct.get("apiUrl") != new_api_url:
                        acct["apiUrl"] = new_api_url
                        changed = True

                tools_cfg = config.setdefault("tools", {})
                allow = tools_cfg.setdefault("allow", [])
                for tool_name in STAFFOS_TOOL_NAMES:
                    if tool_name not in allow:
                        allow.append(tool_name)
                        changed = True

                if changed:
                    await _write_config_file(fs, config)
                    repaired.append({"id": inst.id, "name": inst.name, "workspaces": workspace_ids})
                else:
                    skipped.append({"id": inst.id, "name": inst.name, "reason": "already correct"})
        except Exception as e:
            failed.append({"id": inst.id, "name": inst.name, "error": str(e)})

    logger.info(
        "repair_channel_account_urls: repaired=%d skipped=%d failed=%d",
        len(repaired), len(skipped), len(failed),
    )
    return {"repaired": repaired, "skipped": skipped, "failed": failed}


async def startup_plugin_sync(db: AsyncSession) -> dict:
    """Scan all active OpenClaw instances and update stale plugin files.

    Called as a background task during backend startup.
    Only updates files — does NOT restart instances.
    """
    from app.models.workspace_agent import WorkspaceAgent

    wa_result = await db.execute(
        select(WorkspaceAgent.instance_id)
        .where(WorkspaceAgent.deleted_at.is_(None))
        .distinct()
    )
    instance_ids_with_workspace = {r.instance_id for r in wa_result.all()}

    if not instance_ids_with_workspace:
        logger.info("startup_plugin_sync: 无 WorkspaceAgent 记录，跳过")
        return {"updated": 0, "skipped": 0, "failed": 0}

    inst_result = await db.execute(
        select(Instance).where(
            Instance.id.in_(instance_ids_with_workspace),
            Instance.deleted_at.is_(None),
            Instance.runtime == "openclaw",
            Instance.status == "running",
        )
    )
    instances = list(inst_result.scalars().all())

    updated_count = 0
    skipped_count = 0
    failed_list: list[dict] = []

    for inst in instances:
        try:
            async with remote_fs(inst, db) as fs:
                updated = await _sync_stale_plugins(fs, inst)
                if updated:
                    updated_count += 1
                else:
                    skipped_count += 1
        except Exception as e:
            failed_list.append({"id": inst.id, "name": inst.name, "error": str(e)})
            logger.warning(
                "startup_plugin_sync: 实例 %s 同步失败: %s", inst.name, e,
            )

    logger.info(
        "startup_plugin_sync: updated=%d skipped=%d failed=%d",
        updated_count, skipped_count, len(failed_list),
    )
    return {
        "updated": updated_count,
        "skipped": skipped_count,
        "failed": len(failed_list),
    }


async def startup_ensure_default_tools(db: AsyncSession) -> dict:
    """Ensure all running OpenClaw instances have web_fetch and exec tools.

    Called as a background task during backend startup.
    Compatible with already-created instances that may not have these tools.
    """
    inst_result = await db.execute(
        select(Instance).where(
            Instance.deleted_at.is_(None),
            Instance.runtime == "openclaw",
            Instance.status == "running",
        )
    )
    instances = list(inst_result.scalars().all())

    ensured_count = 0
    skipped_count = 0
    failed_list: list[dict] = []

    for inst in instances:
        try:
            async with remote_fs(inst, db):
                await ensure_default_tools(inst, db)
                ensured_count += 1
        except Exception as e:
            failed_list.append({"id": inst.id, "name": inst.name, "error": str(e)})
            logger.warning(
                "startup_ensure_default_tools: 实例 %s 失败: %s", inst.name, e,
            )

    logger.info(
        "startup_ensure_default_tools: ensured=%d skipped=%d failed=%d",
        ensured_count, skipped_count, len(failed_list),
    )
    return {
        "ensured": ensured_count,
        "skipped": skipped_count,
        "failed": len(failed_list),
    }
