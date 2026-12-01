"""工具启停状态的读写：清单来源与落盘位置随引擎而异。

- **openclaw**：内置工具编译在引擎里，实例上没有清单文件可读，只能读写
  ``.openclaw/openclaw.json`` 的 ``tools.deny``（被禁用的工具名列表）。适配器
  因此只返回 deny，工具清单交由前端内置分组渲染。
- **qwenpaw**：清单与启停都在 per-agent 的 ``agent.json``
  （``tools.builtin_tools.<name>.enabled``）。agent.json 未写 ``tools`` 时回退
  根 ``config.json`` 的同名节点——引擎自身的 ``build_fallback_agent_profile_config``
  也是这么回退的。引擎每轮对话经 ``load_agent_config`` 按 mtime 重读 agent.json，
  故改动下一轮对话即生效，无需重启。
- **dataagent**：引擎是 Claude Code 的派生物，没有单独的工具启停位——禁用就是权限
  规则。读写 ``settings.json`` 的 ``permissions.deny``，并且是唯一一个能把**逐工具
  审批策略**（``permissions.ask`` / ``allow``）下发给引擎自己执行的适配器。
  settings 在每条会话的 CLI 子进程启动时读，故改动对新建会话生效。

MCP Server 配置同步：
- **openclaw**：写入 ``openclaw.json`` 的 ``mcpServers`` 节点（JSONC）。
- **qwenpaw**：写入 DriverCard YAML 文件（``drivers/mcp/{name}.yaml``），
  与 QwenPaw v2.0+ 的 DriverCard 系统兼容。
- **dataagent**：写入 ``dataagent.json`` 的 ``mcpServers`` 节点（纯 JSON），
  结构与 openclaw 同构。

未注册适配器的引擎按「无清单、不可写」处理。
"""

from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

import yaml

from app.utils.jsonc import parse_config_json

if TYPE_CHECKING:
    from app.services.nfs_mount import RemoteFS

logger = logging.getLogger(__name__)

_QWENPAW_CONFIG_REL = ".qwenpaw/config.json"


@dataclass(frozen=True)
class ToolItem:
    """实例上一个可启停的工具。"""

    name: str
    description: str
    enabled: bool


@dataclass(frozen=True)
class ToolsState:
    """实例当前的工具清单与禁用集。

    ``tools`` 为 ``None`` 表示该引擎在实例侧没有可读的工具清单（调用方自行决定
    如何展示）；``deny`` 恒为被禁用的工具名列表。
    """

    deny: list[str]
    tools: list[ToolItem] | None = None


class ToolStateAdapter(ABC):
    """引擎相关的工具启停读写。"""

    def for_agent(self, agent_key: str | None) -> ToolStateAdapter:
        """返回绑定到 ``agent_key`` 工作区的适配器。

        适配器以单例注册在 ``RuntimeSpec`` 上，凡 per-agent 的路径都得按调用
        派生，不能在构造时固定。无多 agent 概念的引擎沿用默认实现返回自身。
        """
        return self

    @abstractmethod
    async def read(self, fs: RemoteFS) -> ToolsState:
        """读取工具清单与禁用集；配置损坏时抛 ``ValueError``。"""

    @abstractmethod
    async def write(self, fs: RemoteFS, deny: list[str]) -> bool:
        """把 ``deny`` 作为完整禁用集写回；不在其中的工具一律恢复启用。

        返回 ``True`` 表示已写入，``False`` 表示引擎无对应配置文件（调用方决定
        是否算错误）。配置存在但损坏时抛 ``ValueError``。
        """

    @abstractmethod
    async def read_mcp_servers(self, fs: RemoteFS) -> list[dict] | None:
        """读取引擎配置中的 MCP Server 列表。

        返回 ``None`` 表示该引擎不支持 MCP 配置文件读写。
        """

    @abstractmethod
    async def write_mcp_servers(self, fs: RemoteFS, servers: list[dict]) -> bool:
        """把 MCP Server 配置全量写入引擎配置文件。

        ``servers`` 中每条 dict 包含: name, transport, command, url,
        args (list[str]), env (dict), headers (dict), is_active (bool)。
        仅写入 ``is_active=True`` 的 server，并清理不再活跃的残留配置。
        """

    async def write_permission_policy(
        self, fs: RemoteFS, always_ask: list[str], always_allow: list[str],
    ) -> bool:
        """把逐工具审批策略下发到引擎，让引擎自己执行。

        默认不支持（返回 ``False``）：多数引擎没有「事前声明哪些工具要问人」的
        配置位，策略只能留在平台侧由 approval-channel 拦截。支持的引擎覆写它。

        与 ``write`` 的分工：``write`` 管「能不能用」（deny），这里管「用之前要不
        要问人」。一个被 deny 的工具压根不存在，一个 ``always_ask`` 的工具是存在
        的、可用的，只是每次要人点头。
        """
        return False


class OpenClawToolStateAdapter(ToolStateAdapter):
    """openclaw：只读写 ``openclaw.json`` 的 ``tools.deny``，不提供清单。

    MCP Server 配置写入 ``openclaw.json`` 的 ``mcpServers`` 节点。
    """

    def __init__(self, config_rel_path: str = ".openclaw/openclaw.json"):
        self._config_path = config_rel_path

    async def read(self, fs: RemoteFS) -> ToolsState:
        raw = await fs.read_text(self._config_path)
        if not raw:
            return ToolsState(deny=[], tools=None)
        try:
            cfg = parse_config_json(raw)
        except ValueError:
            logger.warning("openclaw.json 无法解析，工具禁用集按空处理")
            return ToolsState(deny=[], tools=None)
        tools = cfg.get("tools") if isinstance(cfg, dict) else None
        deny: list[str] = []
        if isinstance(tools, dict) and isinstance(tools.get("deny"), list):
            deny = [d for d in tools["deny"] if isinstance(d, str)]
        return ToolsState(deny=deny, tools=None)

    async def write(self, fs: RemoteFS, deny: list[str]) -> bool:
        raw = await fs.read_text(self._config_path)
        if raw is None:
            return False
        cfg = parse_config_json(raw) if raw.strip() else {}
        if not isinstance(cfg, dict):
            raise ValueError("openclaw.json 根节点不是对象")

        tools = cfg.get("tools")
        if not isinstance(tools, dict):
            tools = {}
        if deny:
            tools["deny"] = sorted(deny)
        else:
            tools.pop("deny", None)
        cfg["tools"] = tools
        await fs.write_text(
            self._config_path, json.dumps(cfg, ensure_ascii=False, indent=2),
        )
        return True

    async def read_mcp_servers(self, fs: RemoteFS) -> list[dict] | None:
        raw = await fs.read_text(self._config_path)
        if not raw:
            return []
        try:
            cfg = parse_config_json(raw)
        except ValueError:
            logger.warning("openclaw.json 无法解析，MCP 配置按空处理")
            return []
        mcp_servers = cfg.get("mcpServers") if isinstance(cfg, dict) else None
        if not isinstance(mcp_servers, dict):
            return []
        result: list[dict] = []
        for name, cfg_entry in mcp_servers.items():
            if not isinstance(cfg_entry, dict):
                continue
            result.append({
                "name": name,
                "transport": str(cfg_entry.get("type") or "stdio"),
                "command": str(cfg_entry.get("command") or ""),
                "url": str(cfg_entry.get("url") or ""),
                "args": list(cfg_entry.get("args") or []),
                "env": dict(cfg_entry.get("env") or {}),
                "headers": dict(cfg_entry.get("headers") or {}),
                "is_active": True,
            })
        return result

    async def write_mcp_servers(self, fs: RemoteFS, servers: list[dict]) -> bool:
        raw = await fs.read_text(self._config_path)
        if raw is None:
            return False
        cfg = parse_config_json(raw) if raw.strip() else {}
        if not isinstance(cfg, dict):
            raise ValueError("openclaw.json 根节点不是对象")

        mcp_servers: dict[str, dict] = {}
        for s in servers:
            if not s.get("is_active", True):
                continue
            entry: dict = {"type": s.get("transport") or "stdio"}
            if s.get("command"):
                entry["command"] = s["command"]
            if s.get("args"):
                entry["args"] = list(s["args"])
            if s.get("env"):
                entry["env"] = dict(s["env"])
            if s.get("url"):
                entry["url"] = s["url"]
            if s.get("headers"):
                entry["headers"] = dict(s["headers"])
            mcp_servers[s["name"]] = entry
        cfg["mcpServers"] = mcp_servers
        await fs.write_text(
            self._config_path, json.dumps(cfg, ensure_ascii=False, indent=2),
        )
        return True


class QwenPawToolStateAdapter(ToolStateAdapter):
    """qwenpaw：清单与启停都在 agent.json 的 ``tools.builtin_tools``。

    MCP Server 配置写入 DriverCard YAML 文件（``drivers/mcp/{name}.yaml``），
    与 QwenPaw v2.0+ 的 DriverCard 系统兼容。
    """

    def __init__(
        self,
        workspace_rel: str | None = None,
        config_rel_path: str = _QWENPAW_CONFIG_REL,
    ):
        from app.services.runtime.registries.runtime_registry import (
            QWENPAW_AGENT_WORKSPACE_REL_TPL,
            render_agent_path,
        )

        # 走模板常量而非 agent_workspace_rel_for：本类的单例是 RuntimeSpec 的
        # 构造参数，此刻 qwenpaw 尚未注册，反查注册表只会拿到 openclaw 的回退。
        workspace_rel = workspace_rel or render_agent_path(
            QWENPAW_AGENT_WORKSPACE_REL_TPL, None,
        )
        self._workspace_rel = workspace_rel
        self._agent_config_rel = f"{workspace_rel}/agent.json"
        self._config_path = config_rel_path
        self._mcp_cards_dir = f"{workspace_rel}/drivers/mcp"

    def for_agent(self, agent_key: str | None) -> QwenPawToolStateAdapter:
        """agent.json 与 DriverCard 都在 per-agent 工作区下，按 agent 派生。"""
        from app.services.runtime.registries.runtime_registry import (
            QWENPAW_AGENT_WORKSPACE_REL_TPL,
            render_agent_path,
        )

        workspace_rel = render_agent_path(
            QWENPAW_AGENT_WORKSPACE_REL_TPL, agent_key,
        )
        if workspace_rel == self._workspace_rel:
            return self
        return QwenPawToolStateAdapter(
            workspace_rel=workspace_rel, config_rel_path=self._config_path,
        )

    async def read(self, fs: RemoteFS) -> ToolsState:
        builtin = await self._read_catalog(fs)
        if builtin is None:
            return ToolsState(deny=[], tools=None)

        tools: list[ToolItem] = []
        deny: list[str] = []
        for name, entry in builtin.items():
            if not isinstance(entry, dict):
                continue
            enabled = entry.get("enabled") is not False
            if not enabled:
                deny.append(name)
            tools.append(ToolItem(
                name=name,
                description=str(entry.get("description") or ""),
                enabled=enabled,
            ))
        return ToolsState(deny=sorted(deny), tools=tools)

    async def write(self, fs: RemoteFS, deny: list[str]) -> bool:
        raw = await fs.read_text(self._agent_config_rel)
        if raw is None:
            return False
        agent_cfg = json.loads(raw) if raw.strip() else {}
        if not isinstance(agent_cfg, dict):
            raise ValueError("agent.json 根节点不是对象")

        tools = agent_cfg.get("tools")
        if not isinstance(tools, dict):
            tools = {}
        builtin = tools.get("builtin_tools")
        if not isinstance(builtin, dict) or not builtin:
            # agent.json 尚未落 tools 时，引擎按根 config.json 兜底；这里同样以它
            # 为蓝本落一份完整清单，避免只写用户点过的那几个工具。
            builtin = await self._read_root_catalog(fs) or {}
        if not builtin:
            return False

        deny_set = {d for d in deny if isinstance(d, str) and d.strip()}
        for name, entry in builtin.items():
            if not isinstance(entry, dict):
                continue
            entry["enabled"] = name not in deny_set

        tools["builtin_tools"] = builtin
        agent_cfg["tools"] = tools
        await fs.write_text(
            self._agent_config_rel,
            json.dumps(agent_cfg, ensure_ascii=False, indent=2) + "\n",
        )
        return True

    # -- catalog helpers ---------------------------------------------------

    async def _read_catalog(self, fs: RemoteFS) -> dict | None:
        """agent.json 的 builtin_tools，缺失时回退根 config.json 的同名节点。"""
        agent_raw = await fs.read_text(self._agent_config_rel)
        if agent_raw:
            agent_cfg = _parse_json_object(agent_raw, "agent.json")
            tools = agent_cfg.get("tools")
            if isinstance(tools, dict) and isinstance(tools.get("builtin_tools"), dict):
                builtin = tools["builtin_tools"]
                if builtin:
                    return builtin
        return await self._read_root_catalog(fs)

    async def _read_root_catalog(self, fs: RemoteFS) -> dict | None:
        raw = await fs.read_text(self._config_path)
        if not raw:
            return None
        cfg = _parse_json_object(raw, "config.json")
        tools = cfg.get("tools")
        if isinstance(tools, dict) and isinstance(tools.get("builtin_tools"), dict):
            return tools["builtin_tools"]
        return None

    # -- MCP DriverCard helpers --------------------------------------------

    # QwenPaw DriverCard 的 transport 枚举为 stdio | streamable_http | sse，
    # 与平台规范值（stdio | http | sse）在 HTTP 上写法不同，读写时互转。
    _TRANSPORT_TO_CARD = {"http": "streamable_http"}
    _TRANSPORT_FROM_CARD = {"streamable_http": "http"}

    async def read_mcp_servers(self, fs: RemoteFS) -> list[dict] | None:
        listing = await fs.list_dir(self._mcp_cards_dir)
        if listing is None:
            return []
        result: list[dict] = []
        for entry in listing:
            if entry.get("is_dir"):
                continue
            fname = entry.get("name", "")
            if not fname.endswith((".yaml", ".yml")):
                continue
            name_stem = fname.rsplit(".", 1)[0]
            raw = await fs.read_text(f"{self._mcp_cards_dir}/{fname}")
            if not raw:
                continue
            try:
                card = yaml.safe_load(raw)
            except yaml.YAMLError:
                logger.warning("DriverCard %s 无法解析，跳过", fname)
                continue
            if not isinstance(card, dict):
                continue
            endpoint = card.get("endpoint") or {}
            card_transport = str(endpoint.get("transport") or "stdio")
            result.append({
                "name": str(card.get("name") or name_stem),
                "transport": self._TRANSPORT_FROM_CARD.get(card_transport, card_transport),
                "command": str(endpoint.get("command") or ""),
                "url": str(endpoint.get("url") or ""),
                "args": list(endpoint.get("args") or []),
                "env": dict(endpoint.get("env") or {}),
                "headers": dict(endpoint.get("headers") or {}),
                "is_active": bool(card.get("enabled", True)),
            })
        return result

    async def write_mcp_servers(self, fs: RemoteFS, servers: list[dict]) -> bool:
        active_names: set[str] = set()
        for s in servers:
            if not s.get("is_active", True):
                continue
            name = s["name"]
            active_names.add(name)
            transport = s.get("transport") or "stdio"
            endpoint: dict = {"transport": self._TRANSPORT_TO_CARD.get(transport, transport)}
            if transport == "stdio":
                if s.get("command"):
                    endpoint["command"] = s["command"]
                if s.get("args"):
                    endpoint["args"] = list(s["args"])
                if s.get("env"):
                    endpoint["env"] = dict(s["env"])
            else:
                if s.get("url"):
                    endpoint["url"] = s["url"]
                endpoint["headers"] = dict(s.get("headers") or {})
            card = {
                "name": name,
                "protocol": "mcp",
                "endpoint": endpoint,
                "credentials": {},
                "config": {
                    "display_name": name,
                    "description": "",
                    "tools": None,
                },
                "enabled": True,
                "policy": {"default_effect": "ask", "rules": []},
            }
            yaml_text = yaml.safe_dump(
                card, allow_unicode=True, sort_keys=False, default_flow_style=False,
            )
            await fs.write_text(
                f"{self._mcp_cards_dir}/{name}.yaml", yaml_text,
            )

        # 清理不再活跃的 DriverCard YAML 文件
        listing = await fs.list_dir(self._mcp_cards_dir)
        if listing:
            for entry in listing:
                if entry.get("is_dir"):
                    continue
                fname = entry.get("name", "")
                if not fname.endswith((".yaml", ".yml")):
                    continue
                stem = fname.rsplit(".", 1)[0]
                if stem not in active_names:
                    await fs.remove(f"{self._mcp_cards_dir}/{fname}")
        return True


def _parse_json_object(raw: str, label: str) -> dict:
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise ValueError(f"{label} 无法解析: {e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"{label} 根节点不是对象")
    return data


class DataAgentToolStateAdapter(ToolStateAdapter):
    """dataagent：工具启停与审批策略都落在 ``settings.json`` 的 ``permissions`` 节。

    引擎是 Claude Code 的派生物，没有单独的 ``tools.deny``——工具禁用就是权限规则
    ``permissions.deny``。规则形如 ``ToolName`` 或 ``ToolName(pattern)``
    （引擎 ``src/utils/settings/permissionValidation.ts``）。

    **策略同时写两处**（P1-B-2）：

    - **托管级** ``policySettings``：镜像 entrypoint 把
      ``/etc/dataagent/managed-settings.d`` 软链到了
      ``AGENT_CONFIG_DIR/staffos/managed-settings.d``，于是 RemoteFS 写得进去。
      这一档是引擎自己的编辑 UI **改不到**的（``EditableSettingSource`` 明确排除
      ``policySettings``），平台的策略因此拿不掉——这正是「托管」的意思。
    - **用户级** ``AGENT_CONFIG_DIR/settings.json``：老镜像里没有那条软链，只写
      托管级会让策略在滚动升级完成前静默失效。两处同写没有副作用：规则从各个
      来源汇总后按 deny > ask > allow 判定，重复项是幂等的。等所有实例都升到
      带软链的镜像，用户级那一份可以去掉。

    **没有开 ``allowManagedPermissionRulesOnly``**，虽然计划里写了。开了它引擎会
    只认 ``policySettings`` 一个来源，代价是两件事：模板/用户写的
    ``Bash(rm -rf *)`` 这类带 pattern 的细粒度规则全部失效；审批卡上的「总是允许」
    再也存不下来（``permissionsLoader.ts`` 里
    ``savePermissionRules`` 一开头就 ``return false``）。而它想要的「平台策略拿不掉」
    ——靠落在 ``policySettings`` 本身已经拿到了：deny 在任何来源都优先于 allow，
    而这一档用户改不到。

    **生效时机与 qwenpaw 不同**：引擎每条会话 spawn 一个 CLI 子进程，settings 在进程
    启动时读并缓存。改动对**新建的会话**生效，已经在跑的会话要等它重启（换模型或换
    审批档位都会重启，见 bridge 的 ``sessionControl.ts``）。
    """

    #: 权限规则与审批策略。引擎在进程启动时读，非法条目被单独剔除、其余保留。
    _settings_path = ".data-agent/settings.json"
    #: 托管级落点。entrypoint 把 ``/etc/dataagent/managed-settings.d`` 软链到这个
    #: 目录，引擎按文件名字典序合并目录里的每个 ``*.json``
    #: （``utils/settings/settings.ts`` 的 ``loadManagedFileSettings``）。
    #: ``10-`` 前缀给前后插队留出余地。
    _managed_settings_path = (
        ".data-agent/staffos/managed-settings.d/10-staffos.json"
    )
    #: 全局配置，MCP Server 定义在它的 ``mcpServers`` 节（引擎 ``utils/env.ts``
    #: 的 ``getGlobalDataAgentFile``，纯 JSON 不是 JSONC）。
    _global_config_path = ".data-agent/dataagent.json"

    async def read(self, fs: RemoteFS) -> ToolsState:
        cfg = await self._read_settings(fs)
        perms = cfg.get("permissions")
        rules = perms.get("deny") if isinstance(perms, dict) else None
        deny = [
            r for r in rules if isinstance(r, str) and _is_plain_tool_name(r)
        ] if isinstance(rules, list) else []
        # tools=None：内置工具编译在引擎里，实例侧没有清单文件可读，与 openclaw 同。
        return ToolsState(deny=deny, tools=None)

    async def write(self, fs: RemoteFS, deny: list[str]) -> bool:
        """把 ``deny`` 作为完整禁用集写回 ``permissions.deny``。

        **带 pattern 的规则原样保留**：``deny`` 是平台的工具禁用集，只覆盖纯工具名
        那一部分。用户或模板写的 ``Bash(rm -rf *)`` 这类细粒度规则不在平台的表达
        范围内，全量覆盖会把它们悄悄抹掉。
        """
        cfg = await self._read_settings(fs)
        perms = cfg.get("permissions")
        if not isinstance(perms, dict):
            perms = {}
        existing = perms.get("deny")
        kept = [
            r for r in existing
            if isinstance(r, str) and not _is_plain_tool_name(r)
        ] if isinstance(existing, list) else []

        platform_deny = sorted(set(deny))
        merged = platform_deny + sorted(set(kept))
        if merged:
            perms["deny"] = merged
        else:
            perms.pop("deny", None)
        # 托管级只放平台自己那一份：``kept`` 是用户/模板写的规则，把它们抬到
        # 一个用户改不掉的档位上，是替用户做了他没要的决定。
        return await self._write_settings(
            fs, cfg, perms, managed={"deny": platform_deny},
        )

    async def write_permission_policy(
        self, fs: RemoteFS, always_ask: list[str], always_allow: list[str],
    ) -> bool:
        """逐工具策略 → ``permissions.ask`` / ``permissions.allow``。

        两个清单都按平台声明**全量覆盖**：策略是平台这边的事前声明，引擎侧不该有
        平台不知道的第三方来源。与 ``write`` 不同，这里没有「保留带 pattern 的规则」
        一说——``ToolPermissionRule.tool_name`` 只表达工具名。

        **一个必须知道的前提**：``ask`` 规则只在引擎的权限模式会询问时才有意义。
        平台把 ``approval_level`` 设成 ``off`` 时会话跑在 ``bypassPermissions``，
        那时引擎跳过全部询问，``ask`` 形同虚设（``deny`` 仍然生效）。
        """
        cfg = await self._read_settings(fs)
        perms = cfg.get("permissions")
        if not isinstance(perms, dict):
            perms = {}
        managed: dict[str, list[str]] = {}
        for key, names in (("ask", always_ask), ("allow", always_allow)):
            valid = sorted({n for n in names if _is_plain_tool_name(n)})
            dropped = sorted({n for n in names if not _is_plain_tool_name(n)})
            if dropped:
                # 引擎会静默剔除非法规则，这里先记一笔，免得策略悄悄少了一条。
                logger.warning(
                    "dataagent 权限策略里有引擎不认的规则，已跳过: %s", dropped,
                )
            if valid:
                perms[key] = valid
            else:
                perms.pop(key, None)
            managed[key] = valid
        return await self._write_settings(fs, cfg, perms, managed=managed)

    async def read_mcp_servers(self, fs: RemoteFS) -> list[dict] | None:
        raw = await fs.read_text(self._global_config_path)
        if not raw or not raw.strip():
            return []
        try:
            cfg = json.loads(raw)
        except ValueError:
            logger.warning("dataagent.json 无法解析，MCP 配置按空处理")
            return []
        servers = cfg.get("mcpServers") if isinstance(cfg, dict) else None
        if not isinstance(servers, dict):
            return []
        result: list[dict] = []
        for name, entry in servers.items():
            if not isinstance(entry, dict):
                continue
            result.append({
                "name": name,
                # type 在 stdio 上是可选的（引擎 McpStdioServerConfigSchema 为向后
                # 兼容留的），缺省即 stdio。
                "transport": str(entry.get("type") or "stdio"),
                "command": str(entry.get("command") or ""),
                "url": str(entry.get("url") or ""),
                "args": list(entry.get("args") or []),
                "env": dict(entry.get("env") or {}),
                "headers": dict(entry.get("headers") or {}),
                "is_active": True,
            })
        return result

    async def write_mcp_servers(self, fs: RemoteFS, servers: list[dict]) -> bool:
        raw = await fs.read_text(self._global_config_path)
        if raw is None:
            # dataagent.json 由引擎在首次启动时创建。它不在就说明实例还没起来过，
            # 这时候造一个空壳会跟引擎的初始化抢文件，不如让调用方看到 False。
            return False
        cfg = _parse_json_object(raw, "dataagent.json") if raw.strip() else {}

        mcp_servers: dict[str, dict] = {}
        for s in servers:
            if not s.get("is_active", True):
                continue
            entry: dict = {"type": s.get("transport") or "stdio"}
            if s.get("command"):
                entry["command"] = s["command"]
            if s.get("args"):
                entry["args"] = list(s["args"])
            if s.get("env"):
                entry["env"] = dict(s["env"])
            if s.get("url"):
                entry["url"] = s["url"]
            if s.get("headers"):
                entry["headers"] = dict(s["headers"])
            mcp_servers[s["name"]] = entry
        cfg["mcpServers"] = mcp_servers
        await fs.write_text(
            self._global_config_path,
            json.dumps(cfg, ensure_ascii=False, indent=2),
        )
        return True

    async def _read_settings(self, fs: RemoteFS) -> dict:
        raw = await fs.read_text(self._settings_path)
        if not raw or not raw.strip():
            return {}
        return _parse_json_object(raw, "settings.json")

    async def _write_settings(
        self, fs: RemoteFS, cfg: dict, perms: dict, *,
        managed: dict[str, list[str]],
    ) -> bool:
        """写回用户级 settings.json，并把 ``managed`` 那部分同步到托管级落点。

        **文件不存在时创建**，不像 openclaw 那样返回 ``False``。settings.json 不是
        引擎预置的——镜像起来时配置目录里只有 dataagent.json 与 adapters.json，
        照搬「文件不在就不写」会让权限配置永远落不下去。

        ``managed`` 只带本次调用负责的那几个键（``write`` 管 ``deny``，
        ``write_permission_policy`` 管 ``ask`` / ``allow``），其余的保持原样。
        """
        if perms:
            cfg["permissions"] = perms
        else:
            cfg.pop("permissions", None)
        await fs.write_text(
            self._settings_path, json.dumps(cfg, ensure_ascii=False, indent=2),
        )
        await self._sync_managed(fs, managed)
        return True

    async def _sync_managed(
        self, fs: RemoteFS, updates: dict[str, list[str]],
    ) -> None:
        """把平台策略同步到托管级 drop-in 文件。

        读-改-写而不是整份覆盖：``deny`` 与 ``ask`` / ``allow`` 由两个不同的入口
        分别下发，整份覆盖会让后写的那个把先写的抹掉。

        文件坏了就当空的重建，不往上抛：托管级是**附加**的一层保障，用户级那份
        已经写成功了，为了它把整次策略下发判成失败是本末倒置。
        """
        cfg: dict = {}
        raw = await fs.read_text(self._managed_settings_path)
        if raw and raw.strip():
            try:
                cfg = _parse_json_object(raw, "managed-settings drop-in")
            except ValueError as e:
                logger.warning("托管级 settings 无法解析，按空重建: %s", e)
        perms = cfg.get("permissions")
        if not isinstance(perms, dict):
            perms = {}
        for key, names in updates.items():
            if names:
                perms[key] = names
            else:
                perms.pop(key, None)
        if perms:
            cfg["permissions"] = perms
        else:
            # 空对象而不是删文件：引擎按「键数 > 0」判断这一档有没有内容
            # （settings.ts 的 loadManagedFileSettings），写 {} 就等于把策略撤掉。
            cfg.pop("permissions", None)
        await fs.write_text(
            self._managed_settings_path,
            json.dumps(cfg, ensure_ascii=False, indent=2),
        )


def _is_plain_tool_name(rule: str) -> bool:
    """规则是不是一个光秃秃的工具名（不带 ``(pattern)``）。

    平台的工具启停与审批策略都只表达工具名；带 pattern 的规则是引擎侧更细的粒度，
    平台既不生成也不该覆盖。首尾有空白的不算——引擎判非法后会静默剔除。
    """
    return bool(rule) and rule == rule.strip() and "(" not in rule and ")" not in rule


class _NoopToolStateAdapter(ToolStateAdapter):
    """未接入工具管理的引擎：无清单、不可写。"""

    async def read(self, fs: RemoteFS) -> ToolsState:
        return ToolsState(deny=[], tools=None)

    async def write(self, fs: RemoteFS, deny: list[str]) -> bool:
        return False

    async def read_mcp_servers(self, fs: RemoteFS) -> list[dict] | None:
        return None

    async def write_mcp_servers(self, fs: RemoteFS, servers: list[dict]) -> bool:
        return False


_NOOP_TOOL_STATE_ADAPTER = _NoopToolStateAdapter()


def tool_state_adapter_for(
    runtime: str | None, agent_key: str | None = None,
) -> ToolStateAdapter:
    """按引擎取工具启停适配器；未注册的引擎返回空实现。

    ``agent_key`` 只对多 agent 引擎（qwenpaw）有意义，其余引擎忽略。
    """
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY

    spec = RUNTIME_REGISTRY.get(runtime) if runtime else None
    adapter = getattr(spec, "tool_state_adapter", None) if spec else None
    if adapter is None:
        logger.warning("runtime=%s 无 tool_state_adapter，工具启停按不可用处理", runtime)
        return _NOOP_TOOL_STATE_ADAPTER
    return adapter.for_agent(agent_key)
