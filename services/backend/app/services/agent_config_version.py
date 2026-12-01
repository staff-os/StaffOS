"""AI 员工「有效配置」的快照、版本化与乐观锁。

## 快照是派生的，不是写路径推上来的

报告原案是「任何改动有效配置的写路径同时落一条版本」。但改有效配置的写路径散在
至少八个模块（``api/portal/instances.py``、``api/templates.py``、``api/workspaces.py``、
``builtin_agents.py``、``backup_service.py``、``skill_service.py``、``deploy_service.py``、
``collaboration_service.py``）——逐个插桩必然漏，而且漏了没人会发现。

改成现读现算：``build_config_snapshot`` 读一遍 DB，规范化后取 sha256，
与最新版本比对，一样就复用、不一样才 +1 落新行。于是：

- **no-op 检测是同一个机制的副产品**，不用单独做一套
- 漏掉某条写路径不会产生错误数据，只会让新版本延后到下次开会话时才落
- **代价**：版本是「某个会话跑在什么配置上」的记录，**不是编辑日志**。
  两次改动之间没人开会话，只会记下一条净结果

调用点：会话创建时（必须——那正是要钉住的时刻），以及 ``api/portal/instances.py``
里改身份 / 可见性 / 自动路由 / 知识库那四个端点上 best-effort 补一次。

**没有覆盖到的路径会有延迟**，这是明知的取舍：技能装卸、模板应用、备份恢复都
带异步收尾（``skill_service._direct_uninstall`` 之类），要在那些地方准确插桩得
铺一张跨多个落地点的钩子网 —— 用即时性换正确性，不划算。那些改动会在**下次
建会话时**materialize 成新版本。于是「配置变过了」这个提示可能滞后到下一条会话
创建为止。这个特性本来就是归因记录，不是实时监控。

## 可归因，不可重放

会话钉住的版本号用于事后归因与变更提示，**不影响运行**。真正「按钉住的版本跑」
需要配置能在每轮下发，而我们的配置是烘在 Pod 里的（人设文件、技能目录、MCP 配置
都在容器内），那要等「配置与算力解耦」。别把这个字段当成灰度开关用。
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError
from app.models.agent_config_version import AgentConfigVersion
from app.models.base import not_deleted
from app.models.instance import Instance

logger = logging.getLogger(__name__)

# 快照声明自己覆盖了什么、没覆盖什么。随响应返回，免得看的人以为它是全量。
SNAPSHOT_COVERS = {
    "included": [
        "identity", "routing", "runtime", "model", "skills", "knowledge", "mcp",
    ],
    "excluded": [
        # 含凭据，快照要能给人看、能进审计，不能夹带密钥
        "env_vars", "advanced_config", "proxy_token", "wp_api_key",
        "mcp_server.env", "mcp_server.headers",
        # 算力那条线归 DeployRecord / Instance.current_revision 管
        "compute(cpu/mem/replicas/storage/quota)",
        # 运行时状态不是配置
        "status", "health_status", "available_replicas",
        # 人设写在 Pod 文件系统里（agent_template_service._write_persona_files），
        # 不在 DB，且用户事后能在沙箱里改。记一份可能已经过时的人设，比明说没记
        # 更容易让人做错归因。
        "persona_files",
    ],
}


async def build_config_snapshot(db: AsyncSession, instance: Instance) -> dict[str, Any]:
    """读出这个实例此刻的有效配置。

    列表一律排序：顺序变化不该被当成配置变化，否则 hash 天天变、版本号天天涨。

    ``model`` 一节取的是**组织级**默认（见
    ``workbench_service.get_instance_default_provider_model`` 的口径说明）——
    组织换默认模型时每个实例的下一条版本都会 +1。那是对的：这些员工实际用的
    模型确实变了。
    """
    from app.models.instance_llm_override import InstanceLlmOverride
    from app.models.instance_mcp_server import InstanceMcpServer
    from app.models.knowledge import KnowledgeBaseAgent
    from app.models.skill import InstanceSkill, Skill
    from app.services.workbench_service import get_instance_default_provider_model

    skill_rows = (await db.execute(
        select(Skill.slug, InstanceSkill.installed_version)
        .join(InstanceSkill, InstanceSkill.skill_id == Skill.id)
        .where(
            InstanceSkill.instance_id == instance.id,
            not_deleted(InstanceSkill),
            not_deleted(Skill),
        )
    )).all()

    kb_ids = (await db.execute(
        select(KnowledgeBaseAgent.kb_id).where(
            KnowledgeBaseAgent.instance_id == instance.id,
            not_deleted(KnowledgeBaseAgent),
        )
    )).scalars().all()

    mcp_rows = (await db.execute(
        select(InstanceMcpServer).where(
            InstanceMcpServer.instance_id == instance.id,
            not_deleted(InstanceMcpServer),
        )
    )).scalars().all()

    llm_rows = (await db.execute(
        select(InstanceLlmOverride).where(
            InstanceLlmOverride.instance_id == instance.id,
            not_deleted(InstanceLlmOverride),
        )
    )).scalars().all()

    provider_model = await get_instance_default_provider_model(db, instance.id)

    return {
        "identity": {
            "display_name": instance.agent_display_name,
            "description": instance.agent_description,
            "label": instance.agent_label,
            "style": instance.agent_style,
            "visibility": instance.agent_visibility,
        },
        "routing": {
            "auto_dispatch_enabled": bool(instance.auto_dispatch_enabled),
            "proactive_enabled": bool(instance.proactive_enabled),
        },
        "runtime": {
            "engine": instance.runtime,
            "agent_key": instance.agent_key,
            "image_version": instance.image_version,
        },
        "model": {
            "provider": provider_model[0] if provider_model else None,
            "model": provider_model[1] if provider_model else None,
            "allowed_providers": sorted(instance.llm_providers or []),
            "overrides": sorted(
                (
                    {
                        "provider": o.provider,
                        "base_url": o.base_url,
                        "api_type": o.api_type,
                    }
                    for o in llm_rows
                ),
                key=lambda o: o["provider"] or "",
            ),
        },
        "skills": sorted(
            ({"slug": slug, "version": ver} for slug, ver in skill_rows if slug),
            key=lambda s: s["slug"],
        ),
        "knowledge": sorted(k for k in kb_ids if k),
        # env / headers 不进快照：那里面是密钥
        "mcp": sorted(
            (
                {
                    "name": m.name,
                    "transport": m.transport,
                    "command": m.command,
                    "url": m.url,
                    "args": m.args,
                    "is_active": bool(m.is_active),
                }
                for m in mcp_rows
            ),
            key=lambda m: m["name"] or "",
        ),
        "template": {
            "slug": instance.template_slug,
            "version": instance.template_version,
        },
    }


def snapshot_hash(snapshot: dict[str, Any]) -> str:
    """规范化 JSON 的 sha256。

    ``sort_keys`` 保证字典顺序无关；列表的顺序由 ``build_config_snapshot`` 排好，
    这里不再动——列表里的顺序有时是有意义的，不该由 hash 函数替业务做主。
    """
    payload = json.dumps(
        snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def latest_version(
    db: AsyncSession, instance_id: str,
) -> AgentConfigVersion | None:
    """最新的一条配置版本。归档的也算——归档只影响列表展示，不改「最新是谁」。"""
    return (await db.execute(
        select(AgentConfigVersion)
        .where(
            AgentConfigVersion.instance_id == instance_id,
            not_deleted(AgentConfigVersion),
        )
        .order_by(AgentConfigVersion.version.desc())
        .limit(1)
    )).scalar_one_or_none()


async def current_version_number(db: AsyncSession, instance_id: str) -> int | None:
    """只要版本号时的轻量入口（界面上判「配置变过没有」用）。"""
    return await db.scalar(
        select(func.max(AgentConfigVersion.version)).where(
            AgentConfigVersion.instance_id == instance_id,
            not_deleted(AgentConfigVersion),
        )
    )


async def ensure_current_version(
    db: AsyncSession, instance: Instance,
) -> AgentConfigVersion:
    """返回「此刻这份配置」对应的版本，必要时新建一条。

    配置没实质变化就复用现有版本，不产生新行 —— 这就是 no-op 检测。

    **不 commit**：调用方通常还在同一个事务里干别的（建会话、改配置），
    由它统一提交。
    """
    snapshot = await build_config_snapshot(db, instance)
    digest = snapshot_hash(snapshot)

    latest = await latest_version(db, instance.id)
    if latest is not None and latest.snapshot_hash == digest:
        return latest

    row = AgentConfigVersion(
        instance_id=instance.id,
        version=(latest.version + 1) if latest is not None else 1,
        snapshot=snapshot,
        snapshot_hash=digest,
    )
    db.add(row)
    await db.flush()
    return row


async def ensure_current_version_safe(
    db: AsyncSession, instance: Instance,
) -> AgentConfigVersion | None:
    """``ensure_current_version`` 的 best-effort 版本，失败只记日志。

    用在「改完配置顺手更新一下版本号」这类地方：版本记不上是个遗憾，但不该把
    用户真正要做的那件事（改名、装技能）连累成失败。真正必须成功的地方
    （建会话时钉版本）直接用 ``ensure_current_version``。
    """
    try:
        return await ensure_current_version(db, instance)
    except Exception:  # noqa: BLE001 — 配置版本记不上不该拖垮主流程
        logger.warning(
            "记录配置版本失败 instance=%s", instance.id, exc_info=True,
        )
        return None


async def get_version(
    db: AsyncSession, instance_id: str, version: int,
) -> AgentConfigVersion | None:
    """按版本号取一条。归档的也返回：会话钉住的版本不能变成查无此项。"""
    return (await db.execute(
        select(AgentConfigVersion).where(
            AgentConfigVersion.instance_id == instance_id,
            AgentConfigVersion.version == version,
            not_deleted(AgentConfigVersion),
        )
    )).scalar_one_or_none()


async def ensure_version_match(
    db: AsyncSession, instance: Instance, expected: int | None,
) -> None:
    """乐观锁：``expected`` 那一版之后配置有过改动就 409。

    **比的是内容不是版本号**。版本行是惰性 materialize 的（见模块说明），
    技能装卸这类没插桩的路径改完配置后版本号可能还没涨 —— 按版本号比就会漏掉
    真实冲突，让人以为有锁其实没有。所以这里现算一次快照 hash，与 ``expected``
    那一版的 hash 比：任何改动都逃不掉，代价是一次快照构建（写操作本来就稀疏）。

    副作用是它比计数式乐观锁更宽容一点：配置被改走又改回来时放行。那是对的 ——
    调用方基于的内容和当下的内容确实一致。

    ``expected`` 为 None 时直接放行（last-write-wins）——交互式调用方带上它拿到
    冲突检测，CI 里的声明式 apply 循环省略它拿到幂等重放。两种调用方的需求确实
    相反，所以这个字段是可选的而不是必填的。这是 Managed Agents 的做法。

    ``expected`` 指向一条我们没有的版本时同样放行：那说明调用方手里的版本号不
    可能是从我们这儿拿的，拿它当冲突依据只会平白挡住正常请求。
    """
    if expected is None:
        return
    pinned = await get_version(db, instance.id, expected)
    if pinned is None:
        return
    live = snapshot_hash(await build_config_snapshot(db, instance))
    if live == pinned.snapshot_hash:
        return
    current = await current_version_number(db, instance.id)
    raise ConflictError(
        f"配置在 v{expected} 之后已被改动（当前 v{current}），请刷新后重试",
        "errors.instance.config_version_conflict",
        message_params={"expected": str(expected), "current": str(current or expected)},
    )
