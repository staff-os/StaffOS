"""Environment 服务层 —— 托管环境的生命周期与解析。

生命周期语义照抄 Managed Agents：

- **创建**：名称活跃范围内唯一，config 按判别联合校验。
- **更新**：归档后拒绝。无实质变更（config_hash 相同）不刷新 hash。
- **归档**：只读。存量实例继续跑，但不能再改、不能挂给新实例。
- **删除**：仅当没有实例、没有会话引用时。有引用就报 409 并说明引用数 ——
  官方是「仅当没有会话引用它时」，我们扩展到实例，因为实例才是长期持有者。

另有一组 ``resolve_*`` 函数供部署链路调用，把环境声明翻译成部署参数。它们的
共同契约是：**实例没绑环境就返回 None**，调用方沿用既有逻辑。存量实例一律
走这条路，行为不变。
"""

from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.models.environment import Environment, EnvironmentStatus
from app.models.instance import Instance
from app.models.workbench_session import WorkbenchSession
from app.schemas.environment import (
    CloudConfig,
    EnvironmentInfo,
    LimitedNetwork,
    SelfHostedConfig,
    compute_config_hash,
    describe_enforcement,
    is_ip_or_cidr,
    parse_config,
)

logger = logging.getLogger(__name__)


# ── 查询 ──────────────────────────────────────────────────


async def get_environment(env_id: str, db: AsyncSession) -> Environment:
    row = (await db.execute(
        select(Environment).where(
            Environment.id == env_id,
            Environment.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if row is None:
        raise NotFoundError("托管环境不存在", "errors.environment.not_found")
    return row


async def list_environments(
    db: AsyncSession,
    *,
    include_archived: bool = False,
    org_id: str | None = None,
) -> list[Environment]:
    stmt = select(Environment).where(Environment.deleted_at.is_(None))
    if not include_archived:
        stmt = stmt.where(Environment.status == EnvironmentStatus.active)
    if org_id is not None:
        # 平台级环境（org_id 为空）对所有机构可见，不因为带了 org 过滤就消失。
        stmt = stmt.where(
            (Environment.org_id == org_id) | (Environment.org_id.is_(None))
        )
    stmt = stmt.order_by(Environment.created_at.desc())
    return list((await db.execute(stmt)).scalars().all())


async def count_instance_refs(env_id: str, db: AsyncSession) -> int:
    return int((await db.execute(
        select(func.count(Instance.id)).where(
            Instance.environment_id == env_id,
            Instance.deleted_at.is_(None),
        )
    )).scalar_one())


async def count_session_refs(env_id: str, db: AsyncSession) -> int:
    return int((await db.execute(
        select(func.count(WorkbenchSession.id)).where(
            WorkbenchSession.environment_id == env_id,
            WorkbenchSession.deleted_at.is_(None),
        )
    )).scalar_one())


async def to_info(env: Environment, db: AsyncSession) -> EnvironmentInfo:
    """组装详情，含三个派生字段。

    ``networking_enforcement`` 是这个接口最该被读的一段：它说清这份 networking
    声明里哪几条真的落进了 NetworkPolicy、哪几条只是写着好看。
    """
    info = EnvironmentInfo.model_validate(env)
    try:
        cfg = parse_config(env.config)
    except Exception:
        # 手改过的脏数据不该让整个列表接口挂掉，退化成「没有派生信息」。
        logger.warning("环境 %s 的 config 解析失败，派生字段留空", env.id, exc_info=True)
        return info
    info.networking_enforcement = describe_enforcement(cfg)
    if isinstance(cfg, CloudConfig):
        info.packages_manifest = cfg.packages.as_manifest()
    info.instance_count = await count_instance_refs(env.id, db)
    return info


# ── 写入 ──────────────────────────────────────────────────


async def _assert_name_free(name: str, db: AsyncSession, *, exclude_id: str | None = None) -> None:
    stmt = select(Environment.id).where(
        Environment.name == name,
        Environment.deleted_at.is_(None),
    )
    if exclude_id:
        stmt = stmt.where(Environment.id != exclude_id)
    if (await db.execute(stmt)).scalar_one_or_none() is not None:
        raise ConflictError(
            f"已存在同名托管环境：{name}",
            "errors.environment.name_taken",
            message_params={"name": name},
        )


async def create_environment(
    *,
    name: str,
    description: str | None,
    config: CloudConfig | SelfHostedConfig,
    user_id: str,
    db: AsyncSession,
    org_id: str | None = None,
) -> Environment:
    await _assert_name_free(name, db)
    raw = config.model_dump(mode="json")
    env = Environment(
        name=name,
        description=description,
        config=raw,
        config_hash=compute_config_hash(raw),
        org_id=org_id,
        created_by=user_id,
    )
    db.add(env)
    await db.flush()
    logger.info("创建托管环境 %s (%s)，type=%s", name, env.id, raw.get("type"))
    return env


async def update_environment(
    env_id: str,
    db: AsyncSession,
    *,
    name: str | None = None,
    description: str | None = None,
    config: CloudConfig | SelfHostedConfig | None = None,
) -> Environment:
    env = await get_environment(env_id, db)
    if env.is_archived:
        # 归档即只读。要改就先解档——但解档我们不提供：官方也没有。想要新配置
        # 就建一个新环境，这样「哪些实例跑在哪份配置上」始终答得出。
        raise ConflictError(
            "已归档的托管环境是只读的，请新建一个环境",
            "errors.environment.archived_readonly",
        )

    if name is not None and name != env.name:
        await _assert_name_free(name, db, exclude_id=env_id)
        env.name = name
    if description is not None:
        env.description = description
    if config is not None:
        raw = config.model_dump(mode="json")
        new_hash = compute_config_hash(raw)
        # 无实质变更不动 hash —— 对位官方「无变更的 update 不产生新版本」。
        # 我们没有版本，但下游靠 hash 判断「环境改过没有」，空改动刷新它会
        # 让所有实例凭空出现一次「配置已漂移」的提示。
        if new_hash != env.config_hash:
            env.config = raw
            env.config_hash = new_hash
    await db.flush()
    return env


async def archive_environment(env_id: str, db: AsyncSession) -> Environment:
    env = await get_environment(env_id, db)
    if env.is_archived:
        return env
    env.status = EnvironmentStatus.archived
    env.archived_at = func.now()
    await db.flush()
    logger.info("归档托管环境 %s (%s)", env.name, env.id)
    return env


async def delete_environment(env_id: str, db: AsyncSession) -> None:
    """删除。仅当没有实例、没有会话引用时。

    官方是「仅当没有会话引用它时」。我们多查一层实例——实例是环境的长期持有者，
    会话只是过客；放过被实例引用的环境会让那些实例下次部署时解析不到规格。
    """
    env = await get_environment(env_id, db)
    instances = await count_instance_refs(env_id, db)
    sessions = await count_session_refs(env_id, db)
    if instances or sessions:
        raise ConflictError(
            f"仍有 {instances} 个智能体、{sessions} 个会话引用该环境，"
            f"请先解除引用或改用归档",
            "errors.environment.still_referenced",
            message_params={"instances": str(instances), "sessions": str(sessions)},
        )
    env.soft_delete()
    await db.flush()
    logger.info("删除托管环境 %s (%s)", env.name, env.id)


async def assert_assignable(env_id: str, db: AsyncSession) -> Environment:
    """把环境挂给实例之前的校验。归档环境不接新实例。"""
    env = await get_environment(env_id, db)
    if env.is_archived:
        raise BadRequestError(
            "已归档的托管环境不能挂给新的智能体",
            "errors.environment.archived_not_assignable",
        )
    return env


# ── 部署链路的解析 ────────────────────────────────────────


def parse_environment_config(env: Environment) -> CloudConfig | SelfHostedConfig:
    """把一行环境的 config 还原成判别联合。"""
    return parse_config(env.config)


async def resolve_for_instance(
    instance: Instance, db: AsyncSession,
) -> tuple[Environment, CloudConfig | SelfHostedConfig] | None:
    """取实例绑定的环境及其解析后的配置。没绑或解析不了返回 None。"""
    if not instance.environment_id:
        return None
    env = (await db.execute(
        select(Environment).where(
            Environment.id == instance.environment_id,
            Environment.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if env is None:
        logger.warning(
            "实例 %s 引用的环境 %s 不存在，回落到既有部署逻辑",
            instance.id, instance.environment_id,
        )
        return None
    try:
        return env, parse_config(env.config)
    except Exception:
        logger.warning("环境 %s 的 config 解析失败，回落到既有部署逻辑", env.id, exc_info=True)
        return None


def resolve_egress(config: CloudConfig | SelfHostedConfig) -> dict | None:
    """把 networking 声明翻译成 NetworkPolicy 的出口参数。

    返回 None 表示「这份环境对出口没有意见」，调用方沿用既有的全局配置：
    ``unrestricted`` 就是这个意思，它等价于我们既有的黑名单口径。

    返回非 None 时只带 ``allow_cidrs`` 一个键——``limited`` 模式切白名单，
    ``deny_cidrs`` 与 ``allow_ports`` 仍由全局配置决定（前者在白名单模式下只作用于
    放行段内部的抠除，后者是端口维度，与主机白名单正交）。

    **域名形态一条都进不来**：K8s NetworkPolicy 匹配 IP，没有 DNS 维度。
    进不来的那些在 ``describe_enforcement`` 里回显为 ``unenforced_hosts``。
    """
    if isinstance(config, SelfHostedConfig):
        # 自托管环境的容器不是平台拉起来的，下不了策略。
        return None
    net = config.networking
    if not isinstance(net, LimitedNetwork):
        return None
    cidrs = [h for h in net.allowed_hosts if is_ip_or_cidr(h)]
    if not cidrs:
        # 白名单里一条 IP 都没有（全是域名）。此时**不能**把 allow_cidrs 设成空
        # 列表——那会被下游当成「没配白名单」而回落到全放行，比声明的还宽。
        # 也不能真的切白名单，那等于断网。如实返回「管不了」，由回显负责说明。
        logger.info("环境 networking.limited 的 allowed_hosts 全为域名，出口策略未收窄")
        return None
    return {"allow_cidrs": cidrs}


def resolve_compute(config: CloudConfig | SelfHostedConfig) -> dict | None:
    """把 compute 声明翻译成建实例的参数。自托管环境没有这一段。"""
    if not isinstance(config, CloudConfig):
        return None
    c = config.compute
    return {
        "compute_provider": c.provider,
        "cluster_id": c.cluster_id,
        "spec_key": c.spec_key,
        "storage_size": f"{c.storage_gi}Gi",
        "isolation": c.isolation,
    }
