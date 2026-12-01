"""有效工具权限：回答「这个智能体**现在**被允许做什么」。

与 ``TrustPolicy`` 的分工要先说清楚，否则两者会被当成一回事：

- ``TrustPolicy`` 是**授予记录** —— 用户在某次审批弹窗里点了「一直允许」，落一行。
  它只答得出「历史上被授予过什么」。
- 这里是**事前策略** —— 模板声明的规则 + 按来源的默认值。它答得出「现在允许做
  什么」，包括那些从来没被触发过、因而没有任何授予记录的工具。

审计与合规要的是后者。

算法与 ``agent_config_version.build_config_snapshot`` 同构：现读现算，不落表。
权限是配置的派生物，独立存一份就要面对「它和配置不同步了怎么办」。

**策略由谁执行**，有两条互不排斥的路：

1. 平台侧的 ``approval-channel`` 安全插件，在工具调用出隧道之前拦。对所有引擎都
   适用，但默认不加载（见 ``settings.SECURITY_PLUGINS``）。
2. 下发给引擎自己执行（``sync_policy_to_engine``）。只有配置位放得下策略的引擎
   支持——目前只有 dataagent。好处是引擎内部发起的调用（子智能体、引擎自带的定时
   任务）同样受约束，那些根本不经过平台。

两条都没有时，策略只是一份声明。``effective_permissions`` 的 ``enforced`` 会如实
说明当前是哪种情况。
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import not_deleted
from app.models.instance import Instance
from app.models.instance_mcp_server import InstanceMcpServer
from app.models.trust_policy import TrustPolicy
from app.schemas.agent_template_spec import ToolPermissionPolicy

logger = logging.getLogger(__name__)

ALWAYS_ALLOW = "always_allow"
ALWAYS_ASK = "always_ask"

SOURCE_BUILTIN = "builtin"
SOURCE_MCP = "mcp"

# TrustPolicy 里 action_type 的前缀，见 approval_channel.before_execute。
_ACTION_PREFIX = "tool:"


async def policy_for(db: AsyncSession, instance: Instance) -> ToolPermissionPolicy:
    """这个实例生效的审批策略，来源是它建自的那个模板的 spec。

    **现读现算，不在实例上存一份**：策略是模板配置的派生物，独立存一份就要面对
    「它和模板不同步了怎么办」。与 P0-1 的快照同一个道理。

    取不到模板、模板没 spec、spec 里没声明策略——这三种情况一律回落到默认值
    （内置 allow / MCP ask）。默认值本身就是一个安全的策略，不是「没有策略」。
    """
    from app.models.instance_template import InstanceTemplate
    from app.services.agent_template_service import load_spec

    slug = getattr(instance, "template_slug", None)
    if not slug:
        return ToolPermissionPolicy()

    tpl = (await db.execute(
        select(InstanceTemplate).where(
            InstanceTemplate.slug == slug,
            not_deleted(InstanceTemplate),
        ).limit(1)
    )).scalar_one_or_none()
    if tpl is None:
        return ToolPermissionPolicy()

    spec = load_spec(tpl)
    if spec is None:
        return ToolPermissionPolicy()
    return spec.tools.permission_policy


def resolve_config(
    policy: ToolPermissionPolicy, tool_name: str, source: str,
) -> str:
    """一个工具的有效档位。逐条覆盖压过按来源的默认值。"""
    for rule in policy.configs:
        if rule.tool_name == tool_name:
            return rule.config
    return policy.mcp_default if source == SOURCE_MCP else policy.builtin_default


async def engine_policy_rules(
    db: AsyncSession, instance: Instance,
) -> tuple[list[str], list[str]]:
    """策略 → 下发给引擎的 (always_ask, always_allow) 两张规则清单。

    **只下发逐条覆盖与 MCP server，不下发按来源的默认值。** 默认值是「其余的一律
    怎样」，引擎侧要表达它就得枚举内置工具全集，而那份全集随引擎版本增长、后端拿
    不到可靠的一份（``effective_permissions`` 的 docstring 说的是同一件事）。默认
    档位改由会话的权限模式表达：平台每轮下发的 ``approval_level`` 就是它
    （``strict`` 每次都问 / ``smart`` 低风险放行 / ``off`` 不问）。

    MCP server 用 ``mcp__<server>`` 这种 server 级规则表达，引擎认这个形式
    （``permissionValidation.ts``：server-level、``mcp__server__*`` 通配、
    ``mcp__server__tool`` 三种都支持）。这条是 ``mcp_default = always_ask`` 真正
    落地的地方——MCP server 是外部进程，它在 ``tools/list`` 里多报一个工具就等于自己
    给自己发了执行权，逐 server 挂一条 ask 才拦得住。
    """
    policy = await policy_for(db, instance)

    ask: list[str] = []
    allow: list[str] = []
    for rule in policy.configs:
        (ask if rule.config == ALWAYS_ASK else allow).append(rule.tool_name)

    servers = (await db.execute(
        select(InstanceMcpServer).where(
            InstanceMcpServer.instance_id == instance.id,
            InstanceMcpServer.is_active.is_(True),
            not_deleted(InstanceMcpServer),
        )
    )).scalars().all()
    for srv in servers:
        # server 名已在 configs 里被逐条覆盖过时，上面那轮已经收了，别重复。
        if any(r.tool_name == srv.name for r in policy.configs):
            continue
        target = ask if resolve_config(
            policy, srv.name, SOURCE_MCP,
        ) == ALWAYS_ASK else allow
        target.append(f"mcp__{srv.name}")

    return sorted(set(ask)), sorted(set(allow))


async def sync_policy_to_engine(
    db: AsyncSession, instance: Instance, fs,
) -> bool:
    """把逐工具策略写进实例的引擎配置，让引擎自己执行。

    返回 ``False`` 表示该引擎没有承接策略的配置位（适配器默认实现），这时策略仍然
    只是平台侧的声明。

    调用方负责挑时机：策略来自模板 spec，只在建实例、换模板、改 MCP server 时才会
    变，没必要每轮对话同步一次。
    """
    from app.services.runtime.tool_state_adapter import tool_state_adapter_for

    ask, allow = await engine_policy_rules(db, instance)
    adapter = tool_state_adapter_for(getattr(instance, "runtime", None))
    written = await adapter.write_permission_policy(fs, ask, allow)
    if written:
        logger.info(
            "实例 %s 的审批策略已下发到引擎：ask=%d allow=%d",
            instance.id, len(ask), len(allow),
        )
    return written


def engine_enforces_policy(instance: Instance) -> bool:
    """这个实例的引擎认不认下发过去的策略。

    问的是适配器有没有覆写 ``write_permission_policy``，而不是「是不是 dataagent」
    ——加引擎时只要实现那个方法，这里与 ``enforced`` 都会自动跟上。
    """
    from app.services.runtime.tool_state_adapter import (
        ToolStateAdapter,
        tool_state_adapter_for,
    )

    adapter = tool_state_adapter_for(getattr(instance, "runtime", None))
    return (
        type(adapter).write_permission_policy
        is not ToolStateAdapter.write_permission_policy
    )


async def _granted_action_types(
    db: AsyncSession, workspace_id: str, instance_id: str,
) -> set[str]:
    """已经拿到「一直允许」的 action_type 集合。"""
    if not workspace_id:
        return set()
    rows = (await db.execute(
        select(TrustPolicy.action_type).where(
            TrustPolicy.workspace_id == workspace_id,
            TrustPolicy.agent_instance_id == instance_id,
            TrustPolicy.grant_type == "always",
            not_deleted(TrustPolicy),
        )
    )).scalars().all()
    return set(rows)


async def effective_permissions(
    db: AsyncSession, instance: Instance, *, workspace_id: str = "",
) -> dict:
    """这个智能体的有效工具权限。

    **内置工具不逐个枚举**：清单随引擎版本增长，后端没有一份可靠的全集，硬编一份
    就会在下次升引擎时悄悄过期。所以内置那一档只报 ``default`` 与逐条覆盖 ——
    「除了这几个，其余内置工具都按 default 走」本身就是完整的答案。

    MCP 工具反过来要逐个列：它们来自外部进程，是这套策略真正要防的面。这里能列出
    的是 MCP **server**（``InstanceMcpServer``）；具体工具名要连上 server 之后
    ``tools/list`` 才知道，那是运行时的事。
    """
    policy = await policy_for(db, instance)
    granted = await _granted_action_types(db, workspace_id, instance.id)

    servers = (await db.execute(
        select(InstanceMcpServer).where(
            InstanceMcpServer.instance_id == instance.id,
            not_deleted(InstanceMcpServer),
        ).order_by(InstanceMcpServer.name.asc())
    )).scalars().all()

    overrides = [
        {
            "tool_name": r.tool_name,
            "config": r.config,
            "granted_always": f"{_ACTION_PREFIX}{r.tool_name}" in granted,
        }
        for r in sorted(policy.configs, key=lambda r: r.tool_name)
    ]

    return {
        "instance_id": instance.id,
        "builtin": {
            "default": policy.builtin_default,
            "note": "内置工具清单随引擎版本增长，后端不枚举全集；未被覆盖的一律按 default",
        },
        "mcp": {
            "default": policy.mcp_default,
            "servers": [
                {
                    "name": s.name,
                    "transport": s.transport,
                    "is_active": s.is_active,
                    "config": resolve_config(policy, s.name, SOURCE_MCP),
                }
                for s in servers
            ],
            "note": "具体工具名要连上 server 后 tools/list 才知道，这里列的是 server",
        },
        "overrides": overrides,
        "granted_always": sorted(
            a[len(_ACTION_PREFIX):] for a in granted if a.startswith(_ACTION_PREFIX)
        ),
        "enforced": _enforcement_state(instance),
    }


def _enforcement_state(instance: Instance) -> dict:
    """审批策略当前**有没有人执行**，以及是谁在执行。

    这一条必须跟着策略一起返回。两条执行路径都没有时，策略是一份**声明**而不是一道
    门禁——把它显示成「已生效」是这个界面最容易造成的误解。

    - ``platform_chain``：平台侧 approval-channel 在工具调用出隧道前拦。对所有引擎
      适用，默认不加载。
    - ``engine``：策略已下发到引擎的权限配置，由引擎自己执行。只有配置位放得下的
      引擎支持。它比平台链多管一块：引擎**内部**发起的调用（子智能体、引擎自带的
      定时任务）根本不经过平台，只有这条路拦得住。
    """
    from app.core.config import settings

    raw = (settings.SECURITY_PLUGINS or "").strip()
    platform_chain = bool(raw and raw != "[]")
    engine = engine_enforces_policy(instance)

    if platform_chain and engine:
        note = "平台审批链与引擎权限配置都在执行。"
    elif engine:
        note = (
            "由引擎的权限配置执行（含引擎内部发起的调用）。"
            "平台审批链未启用，出隧道前不额外拦截。"
        )
    elif platform_chain:
        note = (
            "由平台审批链执行。引擎内部发起的调用（子智能体、引擎自带的定时任务）"
            "不经过平台，这条路拦不住。"
        )
    else:
        note = (
            "审批链未启用：策略是声明，不拦截实际调用。"
            "在 SECURITY_PLUGINS 里启用 approval-channel 后才会生效。"
        )

    return {
        "active": platform_chain or engine,
        "platform_chain": platform_chain,
        "engine": engine,
        "note": note,
    }
