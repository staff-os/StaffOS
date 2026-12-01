"""RuntimeConfigAdapter — abstracts config file I/O and channel translation per runtime."""

from __future__ import annotations

import copy
import json
import logging
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

import yaml

from app.utils.jsonc import ensure_exec_security, strip_jsonc

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.instance import Instance
    from app.services.nfs_mount import RemoteFS

logger = logging.getLogger(__name__)


class RuntimeConfigAdapter(ABC):
    def for_agent(self, agent_key: str | None) -> RuntimeConfigAdapter:
        """派生一份读写指定 agent 配置的适配器。

        单 agent 引擎（openclaw/hermes）整个容器只有一份配置，忽略 ``agent_key``
        返回自身；多 agent 引擎覆盖此方法指向 per-agent 的配置文件。
        """
        return self

    @abstractmethod
    async def read_config(self, fs: RemoteFS) -> dict | None:
        """Read the full config file. Returns None if not found."""
        ...

    @abstractmethod
    async def write_config(self, fs: RemoteFS, data: dict) -> None:
        """Write the full config file."""
        ...

    @abstractmethod
    def extract_channels(self, config: dict) -> dict:
        """Extract the channels section from the full config."""
        ...

    @abstractmethod
    def merge_channels(self, config: dict, channels: dict) -> dict:
        """Merge channel configs back into the full config, returning the updated config."""
        ...

    @abstractmethod
    async def restart(self, instance: Instance, db: AsyncSession) -> dict:
        """Restart the runtime instance after config changes."""
        ...

    @abstractmethod
    def supported_channels(self) -> list[str]:
        """Return list of channel IDs this runtime supports."""
        ...

    @abstractmethod
    def translate_to_runtime(self, canonical: dict, channel_id: str) -> dict:
        """Translate canonical (camelCase) field names to runtime-native keys."""
        ...

    @abstractmethod
    def translate_from_runtime(self, native: dict, channel_id: str) -> dict:
        """Translate runtime-native keys to canonical (camelCase) field names."""
        ...

    # ── LLM 配置（P2-E-1）────────────────────────────────────────
    #
    # 这一族方法接的是 `llm_config_service` 原本散在五处的 `runtime == "xxx"`
    # 分派。渠道配置那条线早就走适配器了，模型/凭证配置一直没跟上——接第五个
    # 引擎时得把那 15 处逐一读一遍，判断要不要加分支。
    #
    # 都给了默认实现而不是 @abstractmethod：默认值就是今天各条 `else` 分支的
    # 行为（跳过 + 记一行日志）。新引擎按自己有的能力覆写，没有的不用写空方法。
    # 实现体仍留在 `llm_config_service`，这里只做分派——那个模块反过来 import
    # 本模块，所以一律函数内 import，与既有的 `restart()` 同一写法。

    async def write_llm_config(
        self,
        instance: Instance,
        db: AsyncSession,
        configs: list,
        *,
        wp_api_key: str,
        user_keys: dict,
        org_keys: dict,
        use_external_proxy: bool,
        restart_runtime_after_write: bool,
    ) -> None:
        """把一份刚落库的 LLM 配置写成引擎原生的配置文件。"""
        logger.info(
            "实例 %s runtime=%s 暂不支持运行时 LLM 配置注入",
            instance.name, instance.runtime,
        )

    async def sync_llm_config(
        self,
        instance: Instance,
        db: AsyncSession,
        *,
        restart_runtime_after_write: bool,
    ) -> None:
        """按库里的现状重写一遍引擎原生的 LLM 配置。"""
        logger.info(
            "runtime=%s 暂不支持自动同步 LLM 配置，跳过 instance=%s",
            instance.runtime, instance.name,
        )

    async def purge_llm_credentials(self, instance: Instance, db: AsyncSession) -> None:
        """删掉运行时里遗留的 provider 凭证载体（克隆恢复会把源实例的带过来）。"""
        logger.info(
            "runtime=%s 无遗留 LLM 凭证清理逻辑，跳过: instance=%s",
            instance.runtime, instance.name,
        )

    async def ensure_post_deploy_config(
        self, instance: Instance, db: AsyncSession,
    ) -> None:
        """部署 / 重建之后要补写的引擎原生配置（P2-E-3）。

        默认什么都不做。调用方一律吞异常按「非致命」处理——补不上配置的实例还是
        起得来的，用户能进去手动重试，比整单部署判失败好。

        原本这三行注入在部署链路里被抄了四遍（Docker、K8s 的两条分支、重建），
        抄四遍意味着加一步时要记得四个地方都改。
        """
        return None

    async def clear_workspace_session(
        self, fs: RemoteFS, workspace_id: str, agent_key: str | None = None,
    ) -> None:
        """清掉引擎侧这个工作区的会话文件（P2-E-5）。

        清空工作区消息之后，引擎自己那份会话历史不清就会「记得」已经删掉的对话。
        会话存在哪、是不是按工作区分文件，各家不一样——正是适配器该管的事。

        默认什么都不做：没有落盘会话的引擎没有可清的东西。
        """
        return None

    async def list_slash_commands(
        self,
        fs: RemoteFS,
        *,
        workspace_id: str = "",
        session_id: str = "",
    ) -> list[dict] | None:
        """引擎自报的斜杠命令清单。``None`` = 这个引擎没有这条通路。

        工作台的输入框用 ``/`` 唤起命令，清单必须向引擎要而不是平台自己编：
        QwenPaw 的命令除内置那批外，插件与 mode 还会在 workspace bootstrap 时
        往注册表里动态加（``workspace.py`` 的 ``bootstrap_plugins``），硬编码一份
        永远追不上；而且平台编的名字会与引擎原生命令**撞名**——同名却被前端吃掉，
        用户以为清了上下文，引擎侧其实一动没动。

        返回 ``None``（默认）时工作台退回平台侧的兜底展开（见工作台
        ``src/agentos/slashCommands.ts``）。返回 ``[]`` 是「引擎支持但此刻一条都没有」，
        与 ``None`` 不是一回事，不要合并。

        ``workspace_id`` / ``session_id`` 只有按会话组织命令的引擎用得上
        （DataAgent 的技能命令依赖会话的 workDir）。
        """
        return None

    def strip_tunnel_identity(self, config: dict) -> None:
        """就地清掉配置里携带的源实例隧道身份（P2-E-5）。

        备份是整包解压覆盖，源实例的 instance_id / token 会一起被带到副本上，
        副本一起来就用源实例的身份去连隧道，把源实例从隧道里顶掉。``enabled``
        保留，副本自己的身份由部署流程重新写入。

        默认什么都不做：只走环境变量拿身份的引擎（hermes、openclaw）配置文件里
        本来就没有可带走的东西。身份写在哪、字段叫什么，只有各自的适配器知道
        ——这正是适配器该管的事。
        """
        return None

    async def before_restart(self, instance: Instance, db: AsyncSession) -> None:
        """重启前置。默认没有。"""
        return None

    async def restart_with_pending_config(
        self, instance: Instance, db: AsyncSession, k8s, deploy_name: str,
    ) -> dict | None:
        """有待应用的 LLM 配置时的重启流程。

        返回 ``None`` 表示这个引擎没有恢复流程，调用方会明确报错——默默按普通
        重启走的话，那份 pending 的配置就丢了。
        """
        return None


class OpenClawConfigAdapter(RuntimeConfigAdapter):

    _CONFIG_REL = ".openclaw/openclaw.json"

    async def read_config(self, fs: RemoteFS) -> dict | None:
        raw = await fs.read_text(self._CONFIG_REL)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass
        try:
            return json.loads(strip_jsonc(raw))
        except json.JSONDecodeError as e:
            raise ValueError(f"openclaw.json 格式无法解析: {e}") from e

    async def write_config(self, fs: RemoteFS, data: dict) -> None:
        ensure_exec_security(data)
        await fs.write_text(
            self._CONFIG_REL,
            json.dumps(data, indent=2, ensure_ascii=False),
        )

    def extract_channels(self, config: dict) -> dict:
        return config.get("channels", {})

    def merge_channels(self, config: dict, channels: dict) -> dict:
        config["channels"] = channels

        plugins = config.setdefault("plugins", {})
        entries = plugins.setdefault("entries", {})
        for cid in channels:
            entries[cid] = {"enabled": True}
        return config

    async def restart(self, instance: Instance, db: AsyncSession) -> dict:
        from app.services.llm_config_service import restart_runtime
        return await restart_runtime(instance, db)

    async def write_llm_config(self, instance, db, configs, **kw) -> None:
        from app.services.llm_config_service import _write_openclaw_runtime_config
        await _write_openclaw_runtime_config(instance, db, configs, **kw)

    async def sync_llm_config(self, instance, db, *, restart_runtime_after_write) -> None:
        # OpenClaw 读配置不需要重启，这个开关对它无意义
        from app.services.llm_config_service import sync_openclaw_llm_config
        await sync_openclaw_llm_config(instance, db)

    async def purge_llm_credentials(self, instance, db) -> None:
        from app.services.llm_config_service import _purge_openclaw_credentials
        await _purge_openclaw_credentials(instance, db)

    async def before_restart(self, instance, db) -> None:
        from app.services.llm_config_service import _sync_openclaw_plugins_before_restart
        await _sync_openclaw_plugins_before_restart(instance, db)

    async def restart_with_pending_config(self, instance, db, k8s, deploy_name):
        from app.services.llm_config_service import _restart_with_openclaw_force_reconfig
        return await _restart_with_openclaw_force_reconfig(instance, db, k8s, deploy_name)

    async def ensure_post_deploy_config(self, instance, db) -> None:
        from app.services.llm_config_service import (
            ensure_default_tools,
            ensure_openclaw_gateway_config,
            ensure_staffos_channel_plugin,
        )

        await ensure_openclaw_gateway_config(instance, db)
        await ensure_default_tools(instance, db)
        # 默认下发 staffos channel plugin，让员工创建后即可访问知识库等与工作区
        # 无关的工具，无需等到加入工作区。重建后同样要补，否则新 Pod 没有
        # plugins.load.paths / tools.allow，agent 看不到 staffos_knowledge。
        await ensure_staffos_channel_plugin(instance, db)

    async def clear_workspace_session(self, fs, workspace_id, agent_key=None) -> None:
        # OpenClaw 整个容器一份主会话，不按工作区分
        from app.services.openclaw_session import clear_main_session
        await clear_main_session(fs)

    def supported_channels(self) -> list[str]:
        return [
            "feishu", "dingtalk", "wecom", "telegram", "discord", "slack", "whatsapp",
            "irc", "signal", "googlechat", "msteams", "matrix",
            "mattermost", "bluebubbles", "nextcloud-talk", "imessage",
            "line", "nostr", "tlon", "twitch", "synology-chat",
            "zalo", "zalouser",
        ]

    # 以 accounts.default 嵌套结构保存的 Channel（OpenClaw 仓库侧 ChannelPlugin 约定）
    _ACCOUNT_NESTED_CHANNELS: tuple[str, ...] = ("dingtalk",)
    _DEFAULT_ACCOUNT_ID: str = "default"

    def translate_to_runtime(self, canonical: dict, channel_id: str) -> dict:
        if channel_id in self._ACCOUNT_NESTED_CHANNELS:
            return self._wrap_account(canonical)
        return canonical

    def translate_from_runtime(self, native: dict, channel_id: str) -> dict:
        if channel_id in self._ACCOUNT_NESTED_CHANNELS:
            return self._unwrap_account(native)
        return native

    def _wrap_account(self, canonical: dict) -> dict:
        # 前端保存时 Portal 已把字段以扁平结构传入
        # 若已是 accounts 嵌套结构（兼容历史配置/高级用户自填），原样透传
        if isinstance(canonical.get("accounts"), dict):
            return canonical

        # 扁平字段中部分属于顶层 channel 级（enabled / 黑白名单策略）保留原位
        # 其余字段归入 accounts.default
        channel_level_keys = {"enabled"}
        account_payload: dict = {}
        top_level: dict = {}
        for k, v in canonical.items():
            if k in channel_level_keys:
                top_level[k] = v
            else:
                account_payload[k] = v

        if not account_payload:
            return {"accounts": {}, **top_level}

        return {
            "accounts": {self._DEFAULT_ACCOUNT_ID: account_payload},
            **top_level,
        }

    def _unwrap_account(self, native: dict) -> dict:
        # 兼容历史扁平结构：若无 accounts，则视为扁平，原样返回
        accounts = native.get("accounts") if isinstance(native, dict) else None
        if not isinstance(accounts, dict):
            return native

        account_cfg = accounts.get(self._DEFAULT_ACCOUNT_ID)
        result: dict = {}
        if isinstance(account_cfg, dict):
            result.update(account_cfg)

        # 透出与 accounts 同级的 channel 级字段（如 enabled）
        for k, v in native.items():
            if k == "accounts":
                continue
            result.setdefault(k, v)
        return result


class HermesConfigAdapter(RuntimeConfigAdapter):

    _CONFIG_REL = ".hermes/config.yaml"
    _SUPPORTED_CHANNELS = ["feishu", "telegram", "discord", "dingtalk"]
    _TOP_LEVEL_FIELD_MIRRORS = {
        "telegram": {
            "extra.require_mention": "require_mention",
            "extra.mention_patterns": "mention_patterns",
            "extra.free_response_chats": "free_response_chats",
        },
        "discord": {
            "extra.require_mention": "require_mention",
            "extra.free_response_channels": "free_response_channels",
        },
    }

    async def read_config(self, fs: RemoteFS) -> dict | None:
        raw = await fs.read_text(self._CONFIG_REL)
        if raw is None:
            return None
        try:
            data = yaml.safe_load(raw) or {}
        except yaml.YAMLError as e:
            raise ValueError(f"hermes config.yaml 格式无法解析: {e}") from e
        if not isinstance(data, dict):
            raise ValueError("hermes config.yaml 根节点必须为对象")
        return data

    async def write_config(self, fs: RemoteFS, data: dict) -> None:
        await fs.write_text(
            self._CONFIG_REL,
            yaml.safe_dump(
                data,
                allow_unicode=True,
                default_flow_style=False,
                sort_keys=False,
            ),
        )

    def extract_channels(self, config: dict) -> dict:
        platforms = config.get("platforms", {})
        if not isinstance(platforms, dict):
            platforms = {}

        result: dict[str, dict] = {}
        for channel_id in self._SUPPORTED_CHANNELS:
            native = platforms.get(channel_id)
            merged = copy.deepcopy(native) if isinstance(native, dict) else {}
            top_level = config.get(channel_id)
            if isinstance(top_level, dict):
                self._apply_top_level_overrides(channel_id, merged, top_level)
            if merged:
                result[channel_id] = merged
        return result

    def merge_channels(self, config: dict, channels: dict) -> dict:
        updated = copy.deepcopy(config)
        platforms = updated.get("platforms", {})
        if not isinstance(platforms, dict):
            platforms = {}
        else:
            platforms = copy.deepcopy(platforms)

        for channel_id in self._SUPPORTED_CHANNELS:
            platforms.pop(channel_id, None)

        for channel_id, channel_config in channels.items():
            if channel_id not in self._SUPPORTED_CHANNELS or not isinstance(channel_config, dict):
                continue
            merged = copy.deepcopy(channel_config)
            if merged:
                merged.setdefault("enabled", True)
                platforms[channel_id] = merged

        updated["platforms"] = platforms

        for channel_id in self._SUPPORTED_CHANNELS:
            top_level = updated.get(channel_id)
            if not isinstance(top_level, dict):
                top_level = {}
            else:
                top_level = copy.deepcopy(top_level)
            for top_key in self._TOP_LEVEL_FIELD_MIRRORS.get(channel_id, {}).values():
                top_level.pop(top_key, None)

            native = platforms.get(channel_id)
            if isinstance(native, dict):
                for native_path, top_key in self._TOP_LEVEL_FIELD_MIRRORS.get(channel_id, {}).items():
                    value = self._get_nested(native, native_path)
                    if value is not None:
                        top_level[top_key] = copy.deepcopy(value)

            if top_level:
                updated[channel_id] = top_level
            else:
                updated.pop(channel_id, None)

        return updated

    async def restart(self, instance: Instance, db: AsyncSession) -> dict:
        return await _restart_container(instance, db)
    async def write_llm_config(self, instance, db, configs, **kw) -> None:
        from app.services.llm_config_service import _write_hermes_runtime_config
        await _write_hermes_runtime_config(instance, db, configs, **kw)

    async def sync_llm_config(self, instance, db, *, restart_runtime_after_write) -> None:
        from app.services.llm_config_service import sync_hermes_llm_config
        await sync_hermes_llm_config(
            instance, db, restart_runtime_after_write=restart_runtime_after_write,
        )

    async def purge_llm_credentials(self, instance, db) -> None:
        from app.services.llm_config_service import _purge_hermes_credentials
        await _purge_hermes_credentials(instance, db)

    async def restart_with_pending_config(self, instance, db, k8s, deploy_name):
        from app.services.llm_config_service import _restart_hermes_with_pending_config
        return await _restart_hermes_with_pending_config(instance, db, k8s, deploy_name)

    async def clear_workspace_session(self, fs, workspace_id, agent_key=None) -> None:
        from app.services.hermes_session import clear_workspace_session
        await clear_workspace_session(fs, workspace_id)


    def supported_channels(self) -> list[str]:
        return list(self._SUPPORTED_CHANNELS)

    def translate_to_runtime(self, canonical: dict, channel_id: str) -> dict:
        from app.services.unified_channel_schema import UNIFIED_CHANNEL_REGISTRY

        defn = UNIFIED_CHANNEL_REGISTRY.get(channel_id)
        if not defn:
            return canonical

        result = copy.deepcopy(canonical)
        for field_def in defn.fields:
            runtime_key = field_def.runtime_key.get("hermes")
            if not runtime_key or field_def.key not in canonical:
                continue
            result.pop(field_def.key, None)
            runtime_value = self._canonical_to_runtime_value(channel_id, field_def.key, canonical[field_def.key])
            if runtime_value is None:
                continue
            self._set_nested(result, runtime_key, runtime_value)
        return result

    def translate_from_runtime(self, native: dict, channel_id: str) -> dict:
        from app.services.unified_channel_schema import UNIFIED_CHANNEL_REGISTRY

        defn = UNIFIED_CHANNEL_REGISTRY.get(channel_id)
        if not defn:
            return native

        remaining = copy.deepcopy(native)
        result: dict[str, object] = {}
        for field_def in defn.fields:
            runtime_key = field_def.runtime_key.get("hermes")
            if not runtime_key:
                continue
            runtime_value = self._get_nested(native, runtime_key)
            if runtime_value is None:
                continue
            result[field_def.key] = self._runtime_to_canonical_value(channel_id, field_def.key, runtime_value)
            self._delete_nested(remaining, runtime_key)

        if isinstance(remaining, dict):
            result.update(remaining)
        return result

    def _apply_top_level_overrides(self, channel_id: str, native: dict, top_level: dict) -> None:
        for native_path, top_key in self._TOP_LEVEL_FIELD_MIRRORS.get(channel_id, {}).items():
            if top_key in top_level:
                self._set_nested(native, native_path, copy.deepcopy(top_level[top_key]))

    @staticmethod
    def _set_nested(data: dict, path: str, value: object) -> None:
        parts = path.split(".")
        cursor = data
        for key in parts[:-1]:
            child = cursor.get(key)
            if not isinstance(child, dict):
                child = {}
                cursor[key] = child
            cursor = child
        cursor[parts[-1]] = value

    @staticmethod
    def _get_nested(data: dict, path: str) -> object | None:
        cursor: object = data
        for key in path.split("."):
            if not isinstance(cursor, dict):
                return None
            cursor = cursor.get(key)
            if cursor is None:
                return None
        return cursor

    @classmethod
    def _delete_nested(cls, data: dict, path: str) -> None:
        parts = path.split(".")
        cursor = data
        parents: list[tuple[dict, str]] = []
        for key in parts[:-1]:
            child = cursor.get(key)
            if not isinstance(child, dict):
                return
            parents.append((cursor, key))
            cursor = child
        cursor.pop(parts[-1], None)

        for parent, key in reversed(parents):
            child = parent.get(key)
            if isinstance(child, dict) and not child:
                parent.pop(key, None)
            else:
                break

    @staticmethod
    def _canonical_to_runtime_value(channel_id: str, field_key: str, value: object) -> object | None:
        if channel_id in {"telegram", "discord"} and field_key == "groupPolicy":
            if value == "mention":
                return True
            if value == "open":
                return False
            return None
        return copy.deepcopy(value)

    @staticmethod
    def _runtime_to_canonical_value(channel_id: str, field_key: str, value: object) -> object:
        if channel_id in {"telegram", "discord"} and field_key == "groupPolicy":
            return "mention" if bool(value) else "open"
        return copy.deepcopy(value)


class QwenPawConfigAdapter(RuntimeConfigAdapter):

    _SUPPORTED_CHANNELS = ["feishu", "telegram", "discord", "dingtalk"]
    # 平台专用 tunnel 渠道，由镜像 entrypoint 维护，不在渠道管理 UI 中展示/覆盖
    _RESERVED_CHANNELS = ("staffos",)

    def __init__(self, agent_key: str | None = None):
        from app.services.runtime.registries.runtime_registry import (
            QWENPAW_AGENT_WORKSPACE_REL_TPL,
            render_agent_path,
        )

        # 渠道配置读的是 per-agent 的 agent.json，不是全局 config.json：
        # QwenPaw 只在 agent.json 缺失时才回落到全局配置去拼一份默认值
        # （load_agent_config -> build_fallback_agent_profile_config），而
        # agent.json 首启即生成，所以写全局配置对已跑起来的实例不产生任何效果。
        # 共享宿主下更是必须 per-agent —— 全局配置是所有客居实例共用的。
        workspace_rel = render_agent_path(QWENPAW_AGENT_WORKSPACE_REL_TPL, agent_key)
        self._agent_key = agent_key
        self._config_rel = f"{workspace_rel}/agent.json"

    def for_agent(self, agent_key: str | None) -> QwenPawConfigAdapter:
        if agent_key == self._agent_key:
            return self
        return QwenPawConfigAdapter(agent_key)

    async def read_config(self, fs: RemoteFS) -> dict | None:
        raw = await fs.read_text(self._config_rel)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            raise ValueError(f"qwenpaw {self._config_rel} 格式无法解析: {e}") from e

    async def write_config(self, fs: RemoteFS, data: dict) -> None:
        await fs.write_text(
            self._config_rel,
            json.dumps(data, indent=2, ensure_ascii=False),
        )

    def extract_channels(self, config: dict) -> dict:
        channels = config.get("channels", {})
        if not isinstance(channels, dict):
            return {}
        return {
            cid: cfg for cid, cfg in channels.items()
            if cid in self._SUPPORTED_CHANNELS
        }

    def merge_channels(self, config: dict, channels: dict) -> dict:
        existing = config.get("channels")
        if not isinstance(existing, dict):
            existing = {}
        merged = {
            cid: cfg for cid, cfg in existing.items()
            if cid in self._RESERVED_CHANNELS or cid not in self._SUPPORTED_CHANNELS
        }
        for cid, channel_config in channels.items():
            if cid not in self._SUPPORTED_CHANNELS or not isinstance(channel_config, dict):
                continue
            entry = copy.deepcopy(channel_config)
            # QwenPaw BaseChannelConfig.enabled 默认 False，写入即视为启用
            entry.setdefault("enabled", True)
            merged[cid] = entry
        config["channels"] = merged
        return config

    async def restart(self, instance: Instance, db: AsyncSession) -> dict:
        from app.services.instance_carrier import is_guest

        if is_guest(instance):
            # 重启容器会打断同宿主里所有邻居；客居实例只需重载自己那个 agent
            from app.services.instance_service import restart_instance
            try:
                await restart_instance(instance.id, db)
                return {"status": "ok", "message": "智能体已重载"}
            except Exception as e:
                logger.error("客居实例 %s 重载失败: %s", instance.name, e)
                return {"status": "error", "message": f"智能体重载失败: {e}"}
        return await _restart_container(instance, db)
    async def write_llm_config(self, instance, db, configs, **kw) -> None:
        from app.services.llm_config_service import _write_qwenpaw_runtime_config
        await _write_qwenpaw_runtime_config(instance, db, configs, **kw)

    async def sync_llm_config(self, instance, db, *, restart_runtime_after_write) -> None:
        from app.services.llm_config_service import sync_qwenpaw_llm_config
        await sync_qwenpaw_llm_config(
            instance, db, restart_runtime_after_write=restart_runtime_after_write,
        )

    async def purge_llm_credentials(self, instance, db) -> None:
        from app.services.llm_config_service import _purge_qwenpaw_credentials
        await _purge_qwenpaw_credentials(instance, db)

    def strip_tunnel_identity(self, config: dict) -> None:
        """共享宿主之后隧道身份是逐 agent 写进 agent.json 的。

        见 qwenpaw_agent_api.write_tunnel_channel。
        """
        channels = config.get("channels")
        if not isinstance(channels, dict):
            return
        entry = channels.get("staffos")
        if not isinstance(entry, dict):
            return
        for key in ("instance_id", "token", "api_url", "tunnel_url"):
            entry.pop(key, None)

    async def restart_with_pending_config(self, instance, db, k8s, deploy_name):
        from app.services.llm_config_service import _restart_qwenpaw_with_pending_config
        return await _restart_qwenpaw_with_pending_config(instance, db, k8s, deploy_name)

    async def clear_workspace_session(self, fs, workspace_id, agent_key=None) -> None:
        # QwenPaw 的会话是 per-agent 的
        from app.services.qwenpaw_session import clear_workspace_session
        await clear_workspace_session(fs, workspace_id, agent_key)

    async def list_slash_commands(
        self, fs, *, workspace_id: str = "", session_id: str = "",
    ) -> list[dict] | None:
        # 命令注册表是 per-agent 的（一个宿主容器住着好几位员工），靠 for_agent
        # 派生时记下的 agent_key 定位。没有 agent_key 就落不到具体 workspace 上，
        # 这时报「不支持」而不是去猜一个：猜错了列出来的是别人的命令。
        if not self._agent_key:
            return None
        from app.services.runtime.qwenpaw_agent_api import list_slash_commands
        return await list_slash_commands(fs, self._agent_key)


    def supported_channels(self) -> list[str]:
        return list(self._SUPPORTED_CHANNELS)

    def translate_to_runtime(self, canonical: dict, channel_id: str) -> dict:
        from app.services.unified_channel_schema import UNIFIED_CHANNEL_REGISTRY
        defn = UNIFIED_CHANNEL_REGISTRY.get(channel_id)
        if not defn:
            return canonical
        result: dict = {}
        for field_def in defn.fields:
            runtime_key = field_def.runtime_key.get("qwenpaw")
            if runtime_key and field_def.key in canonical:
                result[runtime_key] = canonical[field_def.key]
        for k, v in canonical.items():
            if not any(f.key == k for f in defn.fields):
                result[k] = v
        return result

    def translate_from_runtime(self, native: dict, channel_id: str) -> dict:
        from app.services.unified_channel_schema import UNIFIED_CHANNEL_REGISTRY
        defn = UNIFIED_CHANNEL_REGISTRY.get(channel_id)
        if not defn:
            return native
        reverse_map: dict[str, str] = {}
        for field_def in defn.fields:
            runtime_key = field_def.runtime_key.get("qwenpaw")
            if runtime_key:
                reverse_map[runtime_key] = field_def.key
        return {reverse_map.get(k, k): v for k, v in native.items()}


class DataAgentConfigAdapter(RuntimeConfigAdapter):
    """DataAgent：渠道配置即 ``adapters.json``，与 IM Adapter 共用一份文件。

    平台自己的 tunnel 接入写在保留节 ``staffos`` 下（由镜像 entrypoint 的注入
    脚本维护），不在渠道管理 UI 里展示，也不会被 UI 的全量写入抹掉。

    IM 渠道由镜像 entrypoint 按本文件里的 ``enabled`` 拉起对应的 adapter 进程
    （``bun run /app/adapters/<id>/index.ts``），见 artifacts/dataagent-image。
    **``enabled`` 是平台自己的约定字段**——上游的 ``adapters/common/config.ts``
    压根不读它，adapter 一旦被拉起就按配置连上去。所以「关掉一个渠道」的语义是
    「下次重启不再拉起它」，改完要重启容器才生效。

    微信那个 adapter 连的是「微信对话开放平台」（ilinkai.weixin.qq.com），
    与平台渠道注册表里的 ``wecom``（企业微信）不是一回事，暂不接。
    """

    _CONFIG_REL = ".data-agent/adapters.json"
    _SUPPORTED_CHANNELS = ["feishu", "dingtalk"]
    #: adapter 自己在运行期写回配置文件的字段，平台只搬运、不展示也不覆盖。
    #:
    #: ``pairedUsers`` 是 IM 用户发配对码之后由 adapter 追加进来的
    #: （``adapters/common/pairing.ts``）。渠道 UI 是全量写入，不把它摘出来单独
    #: 保留的话，用户在后台改一次任意字段就会把所有已配对用户抹掉，那些人下一条
    #: 消息就被挡在门外了。
    _RUNTIME_STATE_KEYS = ("pairedUsers",)

    async def read_config(self, fs: RemoteFS) -> dict | None:
        raw = await fs.read_text(self._CONFIG_REL)
        if raw is None:
            return None
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ValueError(f"dataagent adapters.json 格式无法解析: {e}") from e
        if not isinstance(data, dict):
            raise ValueError("dataagent adapters.json 根节点必须为对象")
        return data

    async def write_config(self, fs: RemoteFS, data: dict) -> None:
        await fs.write_text(
            self._CONFIG_REL,
            json.dumps(data, indent=2, ensure_ascii=False),
        )

    def extract_channels(self, config: dict) -> dict:
        return {
            cid: {
                k: v for k, v in cfg.items() if k not in self._RUNTIME_STATE_KEYS
            }
            for cid, cfg in config.items()
            if cid in self._SUPPORTED_CHANNELS and isinstance(cfg, dict)
        }

    def merge_channels(self, config: dict, channels: dict) -> dict:
        updated = copy.deepcopy(config)
        # 先清掉受管渠道，再写回本次的全量——UI 里删掉的渠道要真的消失。
        # 保留节与非渠道键（serverUrl / pairing 等）不在清理范围内。
        previous = {
            cid: cfg for cid, cfg in updated.items()
            if cid in self._SUPPORTED_CHANNELS and isinstance(cfg, dict)
        }
        for cid in self._SUPPORTED_CHANNELS:
            updated.pop(cid, None)

        for cid, channel_config in channels.items():
            if cid not in self._SUPPORTED_CHANNELS or not isinstance(channel_config, dict):
                continue
            entry = copy.deepcopy(channel_config)
            entry.setdefault("enabled", True)
            # adapter 自己写回来的运行期状态原样带过来。渠道被删掉再重建时不带
            # ——那时 previous 里已经没有它了，配对关系跟着渠道一起消失才对。
            for key in self._RUNTIME_STATE_KEYS:
                if key in previous.get(cid, {}):
                    entry[key] = copy.deepcopy(previous[cid][key])
            updated[cid] = entry
        return updated

    async def restart(self, instance: Instance, db: AsyncSession) -> dict:
        return await _restart_container(instance, db)
    # write_llm_config 不覆写：凭证意图文件由 sync_llm_config 那条路统一写，
    # 「刚落库就写一遍」对 DataAgent 没有对应动作，走基类的跳过即可。

    async def sync_llm_config(self, instance, db, *, restart_runtime_after_write) -> None:
        from app.services.llm_config_service import sync_dataagent_llm_config
        await sync_dataagent_llm_config(
            instance, db, restart_runtime_after_write=restart_runtime_after_write,
        )

    async def purge_llm_credentials(self, instance, db) -> None:
        from app.services.llm_config_service import _purge_dataagent_credentials
        await _purge_dataagent_credentials(instance, db)

    async def clear_workspace_session(self, fs, workspace_id, agent_key=None) -> None:
        from app.services.dataagent_session import clear_workspace_session
        await clear_workspace_session(fs, workspace_id)

    # 不挂 list_slash_commands —— DataAgent 的斜杠命令**只在 WebSocket 客户端通路上
    # 生效**：`handleUserMessage` 里的 `getDesktopSlashCommand` 是 desktop / H5 直连 WS
    # 时才走到的，平台的 staffos adapter 走的是另一条路，不经过它
    # （dataagent/src/server/ws/handler.ts:380）。
    #
    # 它确实有 `GET /api/sessions/{id}/slash-commands`，但那是**给客户端填菜单**用的：
    # 清单由 CLI 在 init 时上报、服务端只做缓存转发（同文件 :1553），执行在客户端那一侧。
    # 平台照着列出来再原样发过去，命令会被当普通文本喂给模型——实测正是如此，模型自己
    # 回了一句「/clear 是 CLI 内置命令，由客户端直接处理」。
    #
    # 所以 DataAgent 走平台兜底：技能展开成中文指令，动作命令由前端就地执行。

    def strip_tunnel_identity(self, config: dict) -> None:
        """隧道身份写在 adapters.json 的 ``staffos`` 节。

        镜像 entrypoint 下次启动会用副本自己的环境变量覆盖，但不能只指望它——
        恢复到一个不重启的实例上时那条路不会走到。
        """
        entry = config.get("staffos")
        if not isinstance(entry, dict):
            return
        for key in ("instanceId", "token", "apiUrl", "tunnelUrl", "workspaceId"):
            entry.pop(key, None)


    def supported_channels(self) -> list[str]:
        return list(self._SUPPORTED_CHANNELS)

    def translate_to_runtime(self, canonical: dict, channel_id: str) -> dict:
        from app.services.unified_channel_schema import UNIFIED_CHANNEL_REGISTRY

        defn = UNIFIED_CHANNEL_REGISTRY.get(channel_id)
        if not defn:
            return canonical
        result: dict = {}
        for field_def in defn.fields:
            runtime_key = field_def.runtime_key.get("dataagent")
            if runtime_key and field_def.key in canonical:
                result[runtime_key] = canonical[field_def.key]
        for k, v in canonical.items():
            if not any(f.key == k for f in defn.fields):
                result[k] = v
        return result

    def translate_from_runtime(self, native: dict, channel_id: str) -> dict:
        from app.services.unified_channel_schema import UNIFIED_CHANNEL_REGISTRY

        defn = UNIFIED_CHANNEL_REGISTRY.get(channel_id)
        if not defn:
            return native
        reverse_map: dict[str, str] = {}
        for field_def in defn.fields:
            runtime_key = field_def.runtime_key.get("dataagent")
            if runtime_key:
                reverse_map[runtime_key] = field_def.key
        return {reverse_map.get(k, k): v for k, v in native.items()}


async def _restart_container(instance: Instance, db: AsyncSession) -> dict:
    """Generic container restart (SIGTERM + wait)."""
    if instance.compute_provider == "docker":
        from app.services.instance_service import _build_docker_handle, _get_docker_provider
        try:
            provider = _get_docker_provider()
            handle = _build_docker_handle(instance)
            await provider.restart_instance(handle)
            return {"status": "ok", "message": "重启完成"}
        except Exception as e:
            logger.error("Docker 实例 %s 重启失败: %s", instance.name, e)
            return {"status": "error", "message": f"Docker 重启失败: {e}"}

    import asyncio

    from app.services.nfs_mount import _get_k8s_client, _k8s_name

    k8s = await _get_k8s_client(instance, db)
    deploy_name = _k8s_name(instance)

    from app.services.nfs_mount import _find_running_pod
    try:
        pod_name, container = await _find_running_pod(k8s, instance)
        await k8s.exec_in_pod(
            instance.namespace, pod_name,
            ["kill", "-SIGTERM", "1"],
            container=container,
        )
        logger.info("已发送 SIGTERM 到实例 %s 的 PID 1", instance.name)
    except Exception as e:
        logger.warning("exec kill 失败，降级为 Deployment 滚动重启: %s", e)
        await k8s.restart_deployment(instance.namespace, deploy_name)

    for _ in range(30):
        await asyncio.sleep(2)
        pods = await k8s.list_pods(
            instance.namespace,
            f"app.kubernetes.io/name={deploy_name}",
        )
        running = [p for p in pods if p["phase"] == "Running"]
        if running:
            for p in running:
                ready = all(c.get("ready", False) for c in p.get("containers", []))
                if ready:
                    return {"status": "ok", "message": "重启完成"}

    return {"status": "timeout", "message": "重启超时（60s），请检查实例状态"}


_ADAPTERS: dict[str, RuntimeConfigAdapter] = {
    "openclaw": OpenClawConfigAdapter(),
    "hermes": HermesConfigAdapter(),
    "qwenpaw": QwenPawConfigAdapter(),
    "dataagent": DataAgentConfigAdapter(),
}


def get_config_adapter(
    runtime: str, agent_key: str | None = None,
) -> RuntimeConfigAdapter:
    adapter = _ADAPTERS.get(runtime)
    if adapter is None:
        raise ValueError(f"不支持的 runtime: {runtime}")
    return adapter.for_agent(agent_key)
