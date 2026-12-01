"""Backup service: create / list / get / delete / restore / clone.

备份流程：从 Pod/Docker 打包运行时数据 -> 上传 S3
恢复流程：重建 K8s 资源 -> 从 S3 下载 -> 解压到 Pod/Docker
克隆流程：备份源 -> 部署新实例 -> 恢复备份到新实例
"""

import asyncio
import base64
import fnmatch
import io
import json
import logging
import secrets
import shlex
import tarfile
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.models.backup import BackupStatus, BackupType, InstanceBackup
from app.models.cluster import Cluster
from app.models.deploy_record import DeployAction, DeployRecord, DeployStatus
from app.models.instance import Instance, InstanceStatus

if TYPE_CHECKING:
    from app.models.user import User

logger = logging.getLogger(__name__)

TRANSITIONAL_STATUSES = {
    InstanceStatus.deploying,
    InstanceStatus.updating,
    InstanceStatus.rebuilding,
    InstanceStatus.restoring,
    InstanceStatus.deleting,
}

BACKUP_CHUNK_SIZE = 1_048_576  # 1MB per base64 chunk for K8s exec


def assert_not_transitional(instance: Instance) -> None:
    if instance.status in TRANSITIONAL_STATUSES:
        raise ConflictError(
            message=f"实例正在 {instance.status.value}，请等待完成后再操作",
            message_key="errors.instance.in_transitional_state",
        )


# ── 备份范围 ──────────────────────────────────────────────
#
# ``container``：整个数据目录（``.qwenpaw`` / ``.openclaw``）。独占容器的实例走这条，
#   备份里含容器级的 ``config.json``、``.secret/providers``。tar 内路径相对 ``/root``。
#
# ``agent_workspace``：只有本 agent 的工作区。客居实例走这条 —— 它只占容器里的一个
#   子目录，整包会把邻居的会话、记忆、凭证一起打走，恢复更是覆盖掉整个容器。
#   **tar 内路径相对 workspace 根**（``./sessions/...`` 而非 ``.qwenpaw/workspaces/x/...``），
#   源与目标的 ``agent_key`` 因此完全解耦：克隆到另一个 agent_key 时直接解压进
#   目标的工作区即可，不需要重写 tar 里的路径。
BACKUP_SCOPE_CONTAINER = "container"
BACKUP_SCOPE_AGENT = "agent_workspace"

# config_snapshot 的格式版本。2 起带 ``backup_scope`` / ``agent_key``；
# 没有这两个字段的老备份一律按 container 处理（见 _scope_of_backup）。
BACKUP_SCHEMA_VERSION = 2


def _backup_scope_for(instance: Instance) -> str:
    """该实例的备份该按什么范围打包。"""
    from app.services.instance_carrier import is_guest

    return BACKUP_SCOPE_AGENT if is_guest(instance) else BACKUP_SCOPE_CONTAINER


def _scope_of_backup(snapshot: dict) -> str:
    """从 config_snapshot 读备份范围。老备份（无该字段）按整包处理。"""
    scope = snapshot.get("backup_scope")
    return scope if scope in (BACKUP_SCOPE_CONTAINER, BACKUP_SCOPE_AGENT) else BACKUP_SCOPE_CONTAINER


def _agent_workspace_rel(instance: Instance) -> str:
    """本实例的 agent 工作区，相对容器里的 ``/root/``。

    独占实例的 ``agent_key`` 是 ``default``，于是它也有一个确定的工作区路径 ——
    这正是「客居源克隆到独占目标」能对上的原因：两边都只是「某个 agent 的工作区」。
    """
    from app.services.runtime.registries.runtime_registry import agent_workspace_rel_for

    return agent_workspace_rel_for(instance.runtime, getattr(instance, "agent_key", None))


def _source_workspace_rel(snapshot: dict) -> str:
    """``container`` 范围的包里，源实例自己那个工作区的路径。

    独占源的 ``agent_key`` 是 None，落在 ``workspaces/default`` 上 —— 与它在自己
    容器里的实际位置一致，因为整包的 tar 内路径本来就是相对 ``/root/`` 的。
    """
    from app.services.runtime.registries.runtime_registry import agent_workspace_rel_for

    return agent_workspace_rel_for(snapshot.get("runtime"), snapshot.get("agent_key"))


@dataclass(frozen=True)
class _RestorePlan:
    """一个备份包该怎么落到目标实例上。

    ``scope`` 只描述包**是什么**，落点还取决于目标**是什么**，两者组合出三种情形：

    ===================  ==========  =====================================
    包                    目标        落法
    ===================  ==========  =====================================
    agent_workspace       任意        整包 → 目标工作区（包内路径已相对工作区根）
    container             独占        整包 → 容器根，原样覆盖
    container             客居        抽源工作区 → 目标工作区
    ===================  ==========  =====================================

    第三种是自建实例默认 attach 之后才出现的：克隆一个独占实例，副本按默认策略
    挂进宿主。**整包解压到宿主根目录会覆盖掉 config.json 与 .secret/providers**——
    那是宿主和所有邻居共用的，等于用源实例的配置顶掉整个容器。所以这里只把源自己
    那个工作区搬进来，其余一律不动。这也正是 P5 存量实例转 attach 的搬运原语。
    """

    to_workspace: bool
    subdir: str | None = None


def _restore_plan_for(snapshot: dict, target: Instance) -> _RestorePlan:
    from app.services.instance_carrier import is_guest

    if _scope_of_backup(snapshot) == BACKUP_SCOPE_AGENT:
        return _RestorePlan(to_workspace=True)
    if is_guest(target):
        return _RestorePlan(to_workspace=True, subdir=_source_workspace_rel(snapshot))
    return _RestorePlan(to_workspace=False)


def _build_storage_key(instance_id: str, backup_id: str) -> str:
    return f"backups/{instance_id}/{backup_id}.tar.gz"


def _build_config_snapshot(instance: Instance) -> dict:
    return {
        "schema_version": BACKUP_SCHEMA_VERSION,
        # 恢复 / 克隆要据此决定解压到哪一层，必须随备份一起存
        "backup_scope": _backup_scope_for(instance),
        "agent_key": getattr(instance, "agent_key", None),
        "name": instance.name,
        "slug": instance.slug,
        "image_version": instance.image_version,
        "replicas": instance.replicas,
        "cpu_request": instance.cpu_request,
        "cpu_limit": instance.cpu_limit,
        "mem_request": instance.mem_request,
        "mem_limit": instance.mem_limit,
        "env_vars": instance.env_vars,
        "advanced_config": instance.advanced_config,
        "storage_class": instance.storage_class,
        "storage_size": instance.storage_size,
        "service_type": instance.service_type,
        "llm_providers": instance.llm_providers,
        "compute_provider": instance.compute_provider,
        "runtime": instance.runtime,
    }


def _tar_excluded(member_name: str, patterns: tuple[str, ...]) -> bool:
    """按 GNU tar ``--exclude`` 的规则判断这个成员该不该被排除。

    两条备份路径必须对同一个 pattern 得出同样的结论：K8s 那边是容器里的
    ``tar --exclude`` 自己匹配，Docker 这边是本进程用 ``tarfile`` 过滤。这里照
    tar 的规则实现，Docker 侧才不会和 K8s 侧各说各话。

    tar 的规则有两条：pattern 不含 ``/`` 时匹配路径里的**任意一段**；含 ``/`` 时
    对整个成员名做通配匹配（默认 ``--wildcards-match-slash``，``*`` 可以跨 ``/``）。

    原先这里写的是 ``pattern in name`` 的子串匹配，与 tar 差得远：

    - ``*.pyc`` 在 Docker 侧**从来没生效过**——没有哪个路径里含字面量 ``*.pyc``
    - ``node_modules`` 这类无斜杠的名字碰巧两边结果一样，把差异掩盖了下来，
      代价是会误伤 ``my_node_modules_notes.txt`` 这种名字里带它的普通文件
    - 一旦要排除 ``*/staffos/provider.json`` 这种带路径的 pattern，
      Docker 侧就完全不生效——而密钥文件排除正好是这一类
    """
    for pat in patterns:
        if "/" in pat:
            if fnmatch.fnmatchcase(member_name, pat):
                return True
        elif any(fnmatch.fnmatchcase(seg, pat) for seg in member_name.split("/")):
            return True
    return False


def _secret_file_excludes(secret_files: tuple[str, ...]) -> tuple[str, ...]:
    """把密钥文件路径转成两条备份路径都认的 exclude pattern。

    登记的路径以 ``/root/`` 为根（``.data-agent/staffos/provider.json``），
    而 tar 里的成员名分两种：整容器备份是 ``.data-agent/staffos/...``，
    单 agent 备份 ``-C`` 进了工作区、成员名成了 ``./staffos/...``。前面加个 ``*``
    两种都能盖住（tar 默认 ``--wildcards-match-slash``，``*`` 可以跨 ``/``）。
    """
    return tuple(f"*/{rel.split('/', 1)[1]}" if "/" in rel else rel for rel in secret_files)


def _get_runtime_backup_config(runtime: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return (backup_dirs, exclude_patterns) from RuntimeSpec.

    密钥文件一并并进 exclude：它们是平台配置的派生物，备份包里多一份明文
    apiKey 只是多一个泄漏面（恢复时重新下发，见 ``_resync_secret_files``）。
    """
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY
    spec = RUNTIME_REGISTRY.get(runtime)
    if spec:
        excludes = spec.backup_exclude_patterns + _secret_file_excludes(spec.secret_files)
        if spec.backup_dirs:
            return spec.backup_dirs, excludes
        rel = spec.data_dir_container_path.removeprefix("/root/").strip("/")
        return (rel,), excludes
    return (".openclaw",), ("node_modules", "dist", "__pycache__", ".git", "cache", "*.pyc")


# ── CRUD ──────────────────────────────────────────────────

async def create_backup(
    instance_id: str, user_id: str, db: AsyncSession,
    backup_type: BackupType = BackupType.manual,
) -> InstanceBackup:
    """Create a backup record and kick off async backup task."""
    instance = await _load_instance(instance_id, db)
    assert_not_transitional(instance)
    if instance.status != InstanceStatus.running:
        raise BadRequestError(
            message="实例必须处于运行中才能创建备份",
            message_key="errors.backup.instance_not_running",
        )

    backup = InstanceBackup(
        instance_id=instance.id,
        type=backup_type,
        status=BackupStatus.pending,
        config_snapshot=json.dumps(_build_config_snapshot(instance)),
        triggered_by=user_id,
    )
    db.add(backup)
    await db.commit()
    await db.refresh(backup)

    asyncio.create_task(_execute_backup(backup.id, instance.id))
    return backup


async def list_backups(instance_id: str, db: AsyncSession) -> list[InstanceBackup]:
    instance = await _load_instance(instance_id, db)
    result = await db.execute(
        select(InstanceBackup)
        .where(
            InstanceBackup.instance_id == instance.id,
            InstanceBackup.deleted_at.is_(None),
        )
        .order_by(InstanceBackup.created_at.desc())
    )
    return list(result.scalars().all())


async def get_backup(backup_id: str, db: AsyncSession) -> InstanceBackup:
    result = await db.execute(
        select(InstanceBackup).where(
            InstanceBackup.id == backup_id,
            InstanceBackup.deleted_at.is_(None),
        )
    )
    backup = result.scalar_one_or_none()
    if not backup:
        raise NotFoundError("备份不存在", message_key="errors.backup.not_found")
    return backup


async def delete_backup(backup_id: str, db: AsyncSession) -> None:
    backup = await get_backup(backup_id, db)

    if backup.storage_key:
        try:
            from app.services import storage_service
            await storage_service.delete_raw(backup.storage_key)
        except Exception:
            logger.warning("删除备份 S3 对象失败: key=%s", backup.storage_key, exc_info=True)

    backup.soft_delete()
    await db.commit()


# ── Restore ───────────────────────────────────────────────

async def restore_from_backup(
    instance_id: str, backup_id: str, user_id: str, db: AsyncSession,
) -> str:
    """Restore instance from backup. Returns deploy_record.id for SSE progress."""
    instance = await _load_instance(instance_id, db)
    assert_not_transitional(instance)

    backup = await get_backup(backup_id, db)
    if backup.instance_id != instance_id:
        raise BadRequestError(
            message="备份不属于该实例",
            message_key="errors.backup.wrong_instance",
        )
    if backup.status != BackupStatus.completed:
        raise BadRequestError(
            message="备份未完成",
            message_key="errors.backup.not_completed",
        )

    snapshot = json.loads(backup.config_snapshot) if backup.config_snapshot else {}
    if snapshot.get("schema_version", 1) > BACKUP_SCHEMA_VERSION:
        raise BadRequestError(
            message="备份格式版本不兼容，请升级后端后重试",
            message_key="errors.backup.incompatible_schema",
        )

    instance.status = InstanceStatus.restoring
    await db.commit()

    max_rev = await db.execute(
        select(func.coalesce(func.max(DeployRecord.revision), 0)).where(
            DeployRecord.instance_id == instance.id, DeployRecord.deleted_at.is_(None)
        )
    )
    next_rev = max_rev.scalar() + 1
    record = DeployRecord(
        instance_id=instance.id,
        revision=next_rev,
        action=DeployAction.restore,
        image_version=instance.image_version,
        status=DeployStatus.running,
        triggered_by=user_id,
        started_at=datetime.now(timezone.utc),
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)

    asyncio.create_task(_execute_restore(record.id, instance.id, backup.id))
    return record.id


# ── Clone ─────────────────────────────────────────────────

async def clone_instance(
    instance_id: str, new_name: str, user_id: str, db: AsyncSession,
    cluster_id: str | None = None,
) -> tuple[str, str, list[dict]]:
    """Clone instance. Returns (new_instance_id, deploy_record_id, skipped_knowledge_bases)."""
    instance = await _load_instance(instance_id, db)
    assert_not_transitional(instance)
    # 客居源现在也能克隆：备份按 agent 工作区切分，包内路径相对工作区根，
    # 落到副本自己的 agent_key 下即可。副本是独占还是客居由 deploy_instance
    # 按默认载体策略决定（SHARED_HOST_DEFAULT_ATTACH），与源是哪种无关 ——
    # 两种落点它都能解压，正是「包内路径与 agent_key 解耦」换来的
    if instance.status != InstanceStatus.running:
        raise BadRequestError(
            message="实例必须处于运行中才能克隆",
            message_key="errors.clone.instance_not_running",
        )

    backup = await create_backup(instance_id, user_id, db, BackupType.manual)

    target_cluster_id = cluster_id or instance.cluster_id
    env_vars = json.loads(instance.env_vars) if instance.env_vars else {}
    new_token = secrets.token_hex(24)
    env_vars["GATEWAY_TOKEN"] = new_token
    env_vars["OPENCLAW_GATEWAY_TOKEN"] = new_token
    env_vars["STAFFOS_TOKEN"] = new_token

    from app.models.user import User
    from app.schemas.deploy import DeployRequest

    user_result = await db.execute(select(User).where(User.id == user_id))
    user = user_result.scalar_one()

    # 克隆时显式生成 slug：deploy_instance 的 fallback 只做 ascii 化，
    # 中文名称会被全部替换为 "-" → 退化为固定值 "instance" → 第二次克隆必撞
    # uq_instances_slug_active。基于源 slug 加随机后缀，与前端 deriveSlug 设计一致。
    clone_slug = f"{instance.slug}-{secrets.token_hex(3)}"[:63]

    # 客居实例的 cpu/mem/storage 全是 "0"（没有自己的容器与 PVC），直接透传
    # 会撞上 DeployRequest 的最低存储校验（≥20Gi）。副本是独占还是客居由
    # deploy_instance 按默认载体策略决定，与源无关——走客居时 deploy_instance
    # 内部会用 "0" 覆盖，所以这里回落默认值只影响"副本走独占容器"的分支。
    is_carrier_guest = bool(instance.host_instance_id)
    deploy_req = DeployRequest(
        name=new_name,
        slug=clone_slug,
        cluster_id=target_cluster_id,
        image_version=instance.image_version,
        replicas=instance.replicas,
        cpu_request=instance.cpu_request if not is_carrier_guest else "500m",
        cpu_limit=instance.cpu_limit if not is_carrier_guest else "2000m",
        mem_request=instance.mem_request if not is_carrier_guest else "2Gi",
        mem_limit=instance.mem_limit if not is_carrier_guest else "2Gi",
        # 配额不透传的话会回落 DeployRequest 默认值（4 / 8Gi），源实例调大过的
        # namespace 配额在副本上被悄悄降回默认
        quota_cpu=instance.quota_cpu,
        quota_mem=instance.quota_mem,
        storage_class=instance.storage_class,
        storage_size=instance.storage_size if not is_carrier_guest else "80Gi",
        runtime=instance.runtime,
        env_vars=env_vars,
        advanced_config=json.loads(instance.advanced_config) if instance.advanced_config else None,
    )

    from app.services.deploy_service import deploy_instance, register_deploy_task
    deploy_id, ctx = await deploy_instance(deploy_req, user, db)

    task = asyncio.create_task(
        _execute_clone_pipeline(ctx, backup.id, deploy_id)
    )
    register_deploy_task(deploy_id, task)

    new_inst_result = await db.execute(
        select(Instance).where(Instance.id == ctx.instance_id, Instance.deleted_at.is_(None))
    )
    new_instance = new_inst_result.scalar_one()

    skipped_kbs = await _copy_agent_settings(instance, new_instance, db, actor=user)

    return new_instance.id, deploy_id, skipped_kbs


async def _copy_agent_settings(
    source: Instance, target: Instance, db: AsyncSession, actor: "User",
) -> list[dict]:
    """把源实例 DB 侧的智能体设置复制到克隆实例。返回被跳过的知识库清单。

    工作目录（技能/记忆/配置文件）由备份恢复带过去，但人设、模型 provider 配置与
    知识库关联存在 DB 里，不复制的话克隆体没有描述、模型下拉为空、知识库全丢。
    显示名不复制：克隆时用户已给了新名称，沿用会出现两张同名卡片。
    可见性也不复制：克隆体默认 private，是否组织内共享由用户另行决定。

    知识库关联按 *actor*（克隆者）自己的读权限过滤，口径与 kb_service.set_agent_links
    一致：看不到的库不能借克隆授权给自己的副本，私人库只跟着自己创建的智能体走。
    任意登录用户都能克隆组织内共享的智能体，这道过滤是必需的，否则克隆等于绕开
    知识库可见性。被跳过的库不报错——克隆是尽力而为的复制——但要回传给调用方展示，
    否则用户只能事后自己发现副本少了知识库。
    """
    from app.models.base import not_deleted
    from app.models.instance_mcp_server import InstanceMcpServer
    from app.models.instance_provider_config import InstanceProviderConfig
    from app.models.knowledge import KnowledgeBase, KnowledgeBaseAgent
    from app.services.knowledge import permissions

    target.agent_label = source.agent_label
    target.agent_description = source.agent_description
    target.agent_style = source.agent_style
    target.agent_avatar_url = source.agent_avatar_url
    target.agent_theme_color = source.agent_theme_color
    target.llm_providers = source.llm_providers

    provider_configs = (await db.execute(
        select(InstanceProviderConfig).where(
            InstanceProviderConfig.instance_id == source.id,
            not_deleted(InstanceProviderConfig),
        )
    )).scalars().all()
    for cfg in provider_configs:
        db.add(InstanceProviderConfig(
            instance_id=target.id,
            provider=cfg.provider,
            key_source=cfg.key_source,
            selected_models=cfg.selected_models,
            base_url=cfg.base_url,
            api_type=cfg.api_type,
            is_default=cfg.is_default,
        ))

    # MCP 配置只存在平台 DB 里（api/mcp.py 与 portal/mcp.py 都只写库，不下发到运行时
    # 配置文件），备份恢复带不过去，不复制副本的 MCP 列表就是空的。
    # source="skill" 的行不复制：部署管道装技能时会由 _inject_mcp_servers 重新注入，
    # 复制反而会让注入侧的按名去重命中、留下指向源实例技能安装的孤儿行。
    mcp_servers = (await db.execute(
        select(InstanceMcpServer).where(
            InstanceMcpServer.instance_id == source.id,
            InstanceMcpServer.source != "skill",
            not_deleted(InstanceMcpServer),
        )
    )).scalars().all()
    for mcp in mcp_servers:
        db.add(InstanceMcpServer(
            instance_id=target.id,
            name=mcp.name,
            transport=mcp.transport,
            command=mcp.command,
            url=mcp.url,
            args=mcp.args,
            # env 里可能有第三方 Token，但同类凭证在工作目录里已随备份整包过去了，
            # 单独在这里留空只会让副本的 MCP 连不上、且与既有口径不一致
            env=mcp.env,
            headers=mcp.headers,
            is_active=mcp.is_active,
            source=mcp.source,
        ))

    linked_kbs = (await db.execute(
        select(KnowledgeBase)
        .join(KnowledgeBaseAgent, KnowledgeBaseAgent.kb_id == KnowledgeBase.id)
        .where(
            KnowledgeBaseAgent.instance_id == source.id,
            not_deleted(KnowledgeBaseAgent),
            not_deleted(KnowledgeBase),
        )
    )).scalars().all()
    copied_kbs = 0
    skipped_kbs: list[dict] = []
    for kb in linked_kbs:
        if kb.visibility == "private" and kb.created_by != target.created_by:
            logger.info(
                "克隆跳过私人知识库: kb=%s source=%s target=%s", kb.id, source.id, target.id,
            )
            skipped_kbs.append({"id": kb.id, "name": kb.name, "reason": "private"})
            continue
        if not await permissions.can_read_kb(db, kb, actor):
            logger.info(
                "克隆跳过无读权限的知识库: kb=%s actor=%s target=%s", kb.id, actor.id, target.id,
            )
            skipped_kbs.append({"id": kb.id, "name": kb.name, "reason": "no_permission"})
            continue
        db.add(KnowledgeBaseAgent(kb_id=kb.id, instance_id=target.id))
        copied_kbs += 1

    await db.commit()
    logger.info(
        "克隆实例设置已复制: source=%s target=%s providers=%d mcp=%d kbs=%d/%d",
        source.id, target.id, len(provider_configs), len(mcp_servers),
        copied_kbs, len(linked_kbs),
    )
    return skipped_kbs


# ── Internal: backup execution ────────────────────────────

async def _execute_backup(backup_id: str, instance_id: str) -> None:
    from app.core.deps import async_session_factory

    try:
        async with async_session_factory() as db:
            backup = (await db.execute(
                select(InstanceBackup).where(InstanceBackup.id == backup_id)
            )).scalar_one()
            backup.status = BackupStatus.in_progress
            await db.commit()

            instance = (await db.execute(
                select(Instance).where(Instance.id == instance_id, Instance.deleted_at.is_(None))
            )).scalar_one()

            _dirs, exclude_patterns = _get_runtime_backup_config(instance.runtime)
            scope = _backup_scope_for(instance)
            # agent 范围只打包自己的工作区，且 tar 内路径相对 workspace 根
            backup_dirs = (
                (_agent_workspace_rel(instance),) if scope == BACKUP_SCOPE_AGENT else _dirs
            )
            storage_key = _build_storage_key(instance_id, backup_id)

            if instance.compute_provider == "docker":
                data = await _backup_docker(instance, db, backup_dirs, exclude_patterns, scope)
            else:
                data = await _backup_k8s(instance, db, backup_dirs, exclude_patterns, scope)

            from app.services import storage_service
            await storage_service.upload_raw(storage_key, data)

            backup.storage_key = storage_key
            backup.data_size = len(data)
            backup.status = BackupStatus.completed
            backup.completed_at = datetime.now(timezone.utc)
            await db.commit()
            logger.info("备份完成: backup_id=%s instance=%s size=%d", backup_id, instance.name, len(data))

    except Exception as e:
        logger.exception("备份失败: backup_id=%s", backup_id)
        try:
            async with async_session_factory() as db:
                backup = (await db.execute(
                    select(InstanceBackup).where(InstanceBackup.id == backup_id)
                )).scalar_one()
                backup.status = BackupStatus.failed
                backup.message = str(e)[:500]
                await db.commit()
        except Exception:
            logger.exception("更新备份失败状态时出错")


async def _backup_k8s(
    instance: Instance, db: AsyncSession,
    backup_dirs: tuple[str, ...], exclude_patterns: tuple[str, ...],
    scope: str = BACKUP_SCOPE_CONTAINER,
) -> bytes:
    """Backup K8s instance via kubectl exec + base64 chunked transfer.

    容器定位走 ``resolve_carrier``：客居实例没有自己的 Pod，按它的 slug 去找只会
    找空。数据路径则用它自己的 agent_key，两者配合才落在正确的工作区上。
    """
    from app.services.instance_carrier import resolve_carrier

    carrier = await resolve_carrier(instance, db)
    cluster = (await db.execute(
        select(Cluster).where(Cluster.id == carrier.cluster_id)
    )).scalar_one()
    from app.services.runtime.registries.compute_registry import require_k8s_client
    k8s = await require_k8s_client(cluster)

    ns = carrier.namespace
    pod_name = await _find_pod(k8s, ns, carrier.slug or carrier.name)

    exclude_args = []
    for pat in exclude_patterns:
        exclude_args.extend(["--exclude", pat])

    if scope == BACKUP_SCOPE_AGENT:
        # -C 进工作区、打包 `.`：tar 内路径相对 workspace 根，与目标 agent_key 解耦
        tar_cmd = [
            "tar", "czf", "/tmp/backup.tar.gz",
            "-C", f"/root/{backup_dirs[0]}", ".",
        ] + exclude_args
    else:
        tar_cmd = ["tar", "czf", "/tmp/backup.tar.gz", "-C", "/root"] + list(backup_dirs) + exclude_args
    await k8s.exec_in_pod(ns, pod_name, tar_cmd)

    size_output = await k8s.exec_in_pod(
        ns, pod_name,
        ["stat", "-c", "%s", "/tmp/backup.tar.gz"],
    )
    file_size = int(size_output.strip())

    chunks: list[bytes] = []
    offset = 0
    while offset < file_size:
        chunk_cmd = [
            "bash", "-c",
            f"dd if=/tmp/backup.tar.gz bs={BACKUP_CHUNK_SIZE} skip={offset // BACKUP_CHUNK_SIZE} count=1 2>/dev/null | base64",
        ]
        b64_chunk = await k8s.exec_in_pod(ns, pod_name, chunk_cmd)
        chunks.append(base64.b64decode(b64_chunk.strip()))
        offset += BACKUP_CHUNK_SIZE

    await k8s.exec_in_pod(ns, pod_name, ["rm", "-f", "/tmp/backup.tar.gz"])
    return b"".join(chunks)


async def _backup_docker(
    instance: Instance, db: AsyncSession,
    backup_dirs: tuple[str, ...], exclude_patterns: tuple[str, ...],
    scope: str = BACKUP_SCOPE_CONTAINER,
) -> bytes:
    """Backup Docker instance from host filesystem.

    数据目录按**宿主**的 slug 定位（客居实例没有自己的目录），路径里的
    agent_key 保证只打包本实例的工作区。
    """
    from app.services.docker_constants import DOCKER_DATA_DIR
    from app.services.instance_carrier import resolve_carrier

    carrier = await resolve_carrier(instance, db)
    data_root = DOCKER_DATA_DIR / (carrier.slug or carrier.name) / "data"

    def _keep(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
        return None if _tar_excluded(ti.name, exclude_patterns) else ti

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        if scope == BACKUP_SCOPE_AGENT:
            ws = data_root / backup_dirs[0]
            if ws.exists():
                # arcname="." → tar 内路径相对 workspace 根
                tar.add(str(ws), arcname=".", filter=_keep)
        else:
            for d in backup_dirs:
                full_path = data_root / d
                if full_path.exists():
                    tar.add(str(full_path), arcname=d, filter=_keep)
    return buf.getvalue()


# ── Internal: restore execution ───────────────────────────

async def _execute_restore(record_id: str, instance_id: str, backup_id: str) -> None:
    from app.core.deps import async_session_factory
    from app.services.deploy_service import (
        _DeployContext,
        execute_rebuild_pipeline,
    )
    from app.services.instance_carrier import is_guest

    try:
        async with async_session_factory() as db:
            instance = (await db.execute(
                select(Instance).where(Instance.id == instance_id, Instance.deleted_at.is_(None))
            )).scalar_one()
            cluster = (await db.execute(
                select(Cluster).where(Cluster.id == instance.cluster_id)
            )).scalar_one()
            backup = (await db.execute(
                select(InstanceBackup).where(InstanceBackup.id == backup_id)
            )).scalar_one()
            snapshot = json.loads(backup.config_snapshot) if backup.config_snapshot else {}
            plan = _restore_plan_for(snapshot, instance)
            guest = is_guest(instance)

            env_vars = json.loads(instance.env_vars) if instance.env_vars else {}
            advanced = json.loads(instance.advanced_config) if instance.advanced_config else None

            ctx = _DeployContext(
                record_id=record_id,
                instance_id=instance.id,
                cluster_id=cluster.id,
                name=instance.slug or instance.name,
                namespace=instance.namespace,
                image_version=instance.image_version,
                replicas=instance.replicas,
                cpu_request=instance.cpu_request,
                cpu_limit=instance.cpu_limit,
                mem_request=instance.mem_request,
                mem_limit=instance.mem_limit,
                storage_class=instance.storage_class,
                storage_size=instance.storage_size,
                quota_cpu=instance.quota_cpu,
                quota_mem=instance.quota_mem,
                env_vars=env_vars,
                advanced_config=advanced,
                proxy_endpoint=cluster.proxy_endpoint,
                compute_provider=instance.compute_provider,
                runtime=instance.runtime,
            )

        if guest:
            # 客居实例没有自己的容器：重建会拿它的 slug 另起一个，把 agent 从宿主里
            # 割裂出去。它要恢复的只是宿主工作区里的一个目录，容器完全不用动。
            async with async_session_factory() as db:
                inst = (await db.execute(
                    select(Instance).where(
                        Instance.id == instance_id, Instance.deleted_at.is_(None),
                    )
                )).scalar_one()
                inst.status = InstanceStatus.running
                await db.commit()
            logger.info("客居实例恢复：跳过容器重建，只回填工作区 instance=%s", instance_id)
        else:
            await execute_rebuild_pipeline(ctx)

        async with async_session_factory() as db:
            inst = (await db.execute(
                select(Instance).where(Instance.id == instance_id, Instance.deleted_at.is_(None))
            )).scalar_one()

            if inst.status == InstanceStatus.running:
                from app.services import storage_service
                data = await storage_service.download_raw(backup.storage_key)

                if inst.compute_provider == "docker":
                    await _restore_docker_data(inst, db, data, plan)
                else:
                    await _restore_k8s_data(inst, db, data, plan)

                if not guest:
                    # 密钥文件是平台故意排除在备份包外的（见 _secret_file_excludes），
                    # 解压完得按 DB 里的配置重新写一份，否则恢复出来的实例连不上模型。
                    # 客居实例不做：供应商密钥是容器级的，客居写一遍会覆盖邻居的配置
                    # （与 deploy_service 里 should_sync_runtime_llm_config=False 同因）。
                    await _resync_secret_files(inst, db)

                # 恢复的是实例自己的备份，身份没变，只需重启让数据生效。
                # 客居走的是 agent 级 reload，不会打断同宿主的邻居。
                await _restart_runtime_after_restore(inst, db)

                if guest:
                    # 独占路径的部署记录由 execute_rebuild_pipeline 收尾；
                    # 客居没跑那条管线，这里自己把它落成 success
                    rec = (await db.execute(
                        select(DeployRecord).where(
                            DeployRecord.id == record_id, DeployRecord.deleted_at.is_(None),
                        )
                    )).scalar_one_or_none()
                    if rec is not None:
                        rec.status = DeployStatus.success
                        rec.finished_at = datetime.now(timezone.utc)
                        await db.commit()
            else:
                logger.warning("恢复重建阶段失败，跳过数据恢复: instance=%s status=%s", inst.name, inst.status)

    except Exception as e:
        logger.exception("恢复失败: instance_id=%s", instance_id)
        try:
            async with async_session_factory() as db:
                rec = (await db.execute(
                    select(DeployRecord).where(DeployRecord.id == record_id, DeployRecord.deleted_at.is_(None))
                )).scalar_one()
                rec.status = DeployStatus.failed
                rec.message = str(e)[:500]
                rec.finished_at = datetime.now(timezone.utc)
                inst = (await db.execute(
                    select(Instance).where(Instance.id == instance_id, Instance.deleted_at.is_(None))
                )).scalar_one()
                inst.status = InstanceStatus.failed
                await db.commit()
        except Exception:
            logger.exception("更新恢复失败状态时出错")


async def _restore_k8s_data(
    instance: Instance, db: AsyncSession, data: bytes,
    plan: _RestorePlan | None = None,
) -> None:
    """把备份解压回容器。

    ``agent_workspace`` 范围的包内路径是相对工作区根的，于是解压目标就是**本实例
    自己的**工作区 —— 源备份来自哪个 agent_key 不影响结果，克隆到另一个 agent
    也能直接对上。三种落法见 :class:`_RestorePlan`。
    """
    from app.services.instance_carrier import resolve_carrier

    plan = plan or _RestorePlan(to_workspace=False)

    carrier = await resolve_carrier(instance, db)
    cluster = (await db.execute(
        select(Cluster).where(Cluster.id == carrier.cluster_id)
    )).scalar_one()
    from app.services.runtime.registries.compute_registry import require_k8s_client
    k8s = await require_k8s_client(cluster)
    ns = carrier.namespace
    pod = await _find_pod(k8s, ns, carrier.slug or carrier.name)

    encoded = base64.b64encode(data).decode("ascii")
    chunk_size = 98_000
    tmp_b64 = "/tmp/backup.b64"

    await k8s.exec_in_pod(ns, pod, ["rm", "-f", tmp_b64])
    for i in range(0, len(encoded), chunk_size):
        chunk = encoded[i:i + chunk_size]
        await k8s.exec_in_pod(
            ns, pod,
            ["bash", "-c", f"printf '%s' '{chunk}' >> {tmp_b64}"],
        )

    if plan.to_workspace:
        target = shlex.quote(f"/root/{_agent_workspace_rel(instance)}")
        extract = f"tar xzf /tmp/backup.tar.gz -C {target}"
        if plan.subdir:
            # 只取包里的源工作区，并把它这几层前缀剥掉，落进目标工作区的根
            depth = plan.subdir.strip("/").count("/") + 1
            extract += f" --strip-components={depth} {shlex.quote(plan.subdir)}"
        unpack = f"mkdir -p {target} && {extract}"
    else:
        unpack = "tar xzf /tmp/backup.tar.gz -C /root"

    await k8s.exec_in_pod(
        ns, pod,
        ["bash", "-c", f"base64 -d {tmp_b64} > /tmp/backup.tar.gz && {unpack} && rm -f /tmp/backup.tar.gz {tmp_b64}"],
    )


async def _restore_docker_data(
    instance: Instance, db: AsyncSession, data: bytes,
    plan: _RestorePlan | None = None,
) -> None:
    from app.services.docker_constants import DOCKER_DATA_DIR
    from app.services.instance_carrier import resolve_carrier

    plan = plan or _RestorePlan(to_workspace=False)
    carrier = await resolve_carrier(instance, db)
    data_root = DOCKER_DATA_DIR / (carrier.slug or carrier.name) / "data"
    target = (
        data_root / _agent_workspace_rel(instance)
        if plan.to_workspace else data_root
    )
    target.mkdir(parents=True, exist_ok=True)

    buf = io.BytesIO(data)
    with tarfile.open(fileobj=buf, mode="r:gz") as tar:
        if plan.subdir:
            tar.extractall(path=str(target), members=_members_under(tar, plan.subdir))
        else:
            tar.extractall(path=str(target))


def _members_under(tar: tarfile.TarFile, subdir: str) -> list[tarfile.TarInfo]:
    """包里 *subdir* 之下的成员，名字已剥掉这层前缀。

    就地改 ``TarInfo.name`` 是 tarfile 支持的用法，效果等同 GNU tar 的
    ``--strip-components``。目录项本身（名字恰好等于 subdir）剥完是空串，丢弃。
    """
    prefix = subdir.strip("/") + "/"
    picked: list[tarfile.TarInfo] = []
    for member in tar.getmembers():
        name = member.name[2:] if member.name.startswith("./") else member.name
        if not name.startswith(prefix):
            continue
        member.name = name[len(prefix):]
        if member.name:
            picked.append(member)
    return picked


# ── Internal: post-restore fixups ─────────────────────────

async def _resync_secret_files(instance: Instance, db: AsyncSession) -> None:
    """重新下发这个 runtime 的密钥文件（``RuntimeSpec.secret_files``）。

    备份包里没有它们——那是平台故意排除的，明文 apiKey 不该跟着备份到处走。
    实例却是靠它们连模型的，所以解压之后必须补一份。**顺序不能反**：放在解压
    之前会被整目录回填覆盖掉。

    重启交给调用方后面那次统一做，这里不重启：恢复流程本来就要重启一次，
    为写个配置文件再多重启一遍纯属浪费。

    失败不中断恢复。数据已经回来了，模型配置在管理后台点一次「同步」就能补上，
    为它把整个恢复判失败不划算。
    """
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY

    spec = RUNTIME_REGISTRY.get(instance.runtime or "")
    if not (spec and spec.secret_files):
        return

    from app.services.llm_config_service import sync_runtime_llm_config
    try:
        await sync_runtime_llm_config(instance, db, restart_runtime_after_write=False)
    except Exception as e:
        logger.warning(
            "恢复后重新下发密钥文件失败（非致命）instance=%s: %s",
            instance.name, e, exc_info=True,
        )
        return
    logger.info("恢复后已重新下发密钥文件: instance=%s", instance.name)


async def _restart_runtime_after_restore(instance: Instance, db: AsyncSession) -> None:
    """恢复数据后重启运行时，让解压进容器的配置与工作目录生效。

    走 RuntimeConfigAdapter.restart：K8s 对 PID 1 发 SIGTERM（exec 失败则降级为
    Deployment 滚动重启），Docker 委托 DockerComputeProvider.restart_instance。
    早先这里只处理 K8s，docker compose 部署（平台默认形态）恢复完根本不重启，
    容器仍跑在恢复前的状态。
    """
    from app.services.runtime.config_adapter import get_config_adapter

    try:
        adapter = get_config_adapter(instance.runtime, getattr(instance, "agent_key", None))
        result = await adapter.restart(instance, db)
    except Exception:
        logger.exception("恢复数据后重启失败: instance=%s", instance.id)
        return
    logger.info("恢复数据后已重启实例: instance=%s result=%s", instance.id, result)


async def _reset_cloned_runtime_identity(instance: Instance, db: AsyncSession) -> None:
    """把随备份带过来的源实例身份从副本的运行时配置里清掉。

    恢复是整包解压覆盖（见 _restore_k8s_data / _restore_docker_data），源实例配置
    文件里的第三方渠道凭证、平台通道 account（apiToken=源实例网关令牌、
    instanceId=源实例）以及指向 LLM Proxy 的 wp_api_key 会原样落到副本上。副本归
    克隆者所有，不清理的话：
    - 副本以源实例身份回连后端，知识库等工具读到的是源实例的关联；
    - 模型调用记在源实例账上，源实例一旦删除副本直接不可用；
    - 源实例的钉钉/飞书等渠道凭证泄露给克隆者。

    网关令牌在 OpenClaw 落进配置文件（gateway.auth.token 与 staffos 通道的
    apiToken），由 ensure_staffos_channel_plugin 按副本身份重写；qwenpaw 的
    独占实例走环境变量，但共享宿主里的客居实例是逐 agent 写进 agent.json 的，
    由适配器的 strip_tunnel_identity 清掉；hermes 只走环境变量。

    尽力而为：每步失败都只记日志、不阻断克隆。副本实例已经部署出来了，让用户拿到
    一个能进去改配置的实例，好过整单判失败。
    """
    from app.services.nfs_mount import remote_fs
    from app.services.runtime.config_adapter import get_config_adapter

    try:
        adapter = get_config_adapter(instance.runtime, getattr(instance, "agent_key", None))
    except ValueError:
        logger.warning(
            "克隆身份重置: runtime=%s 无配置适配器，跳过: instance=%s",
            instance.runtime, instance.id,
        )
        return

    try:
        async with remote_fs(instance, db) as fs:
            config = await adapter.read_config(fs)
            if config is not None:
                # 传空渠道集即为全量剥离；保留哪些系统渠道由各 runtime 的
                # merge_channels 自行决定（qwenpaw / OpenClaw 都保留 staffos，
                # OpenClaw 的会在下面按副本身份重建）。
                stripped = adapter.merge_channels(config, {})
                # 身份写在哪、字段叫什么只有适配器知道（P2-E-5）
                adapter.strip_tunnel_identity(stripped)
                await adapter.write_config(fs, stripped)
    except Exception:
        logger.exception("克隆身份重置: 剥离渠道配置失败: instance=%s", instance.id)

    from app.services.runtime.registries.runtime_registry import spec_of
    if spec_of(instance.runtime).supports_channel_plugins:
        from app.services.llm_config_service import ensure_staffos_channel_plugin
        # 内部已吞异常；重建 staffos 通道的同时会把 gateway.auth.token
        # 改回副本自己的 proxy_token
        await ensure_staffos_channel_plugin(instance, db)

    try:
        from app.services.llm_config_service import purge_inherited_llm_credentials
        # 必须先清：sync_* 在副本与组织都没有 provider 配置时会提前返回、不覆盖，
        # 源实例的 apiKey（=源 wp_api_key）就会留下继续以源实例身份计费
        await purge_inherited_llm_credentials(instance, db)
    except Exception:
        logger.exception("克隆身份重置: 清除遗留 LLM 凭证失败: instance=%s", instance.id)

    try:
        from app.services.llm_config_service import sync_runtime_llm_config
        # 重启统一放到最后一步，这里只改配置
        await sync_runtime_llm_config(instance, db, restart_runtime_after_write=False)
    except Exception:
        logger.exception("克隆身份重置: 重写 LLM 配置失败: instance=%s", instance.id)


# ── Internal: clone pipeline ──────────────────────────────

async def _execute_clone_pipeline(ctx, backup_id: str, deploy_id: str) -> None:
    """Deploy new instance, then wait for backup + restore data."""
    from app.core.deps import async_session_factory
    from app.services.deploy_service import execute_deploy_pipeline

    await execute_deploy_pipeline(ctx)

    async with async_session_factory() as db:
        new_inst = (await db.execute(
            select(Instance).where(Instance.id == ctx.instance_id, Instance.deleted_at.is_(None))
        )).scalar_one_or_none()
        if not new_inst or new_inst.status != InstanceStatus.running:
            logger.warning("克隆目标实例部署未成功，跳过数据恢复: %s", ctx.instance_id)
            return

        backup = await _wait_for_backup(backup_id)
        if not backup or backup.status != BackupStatus.completed:
            logger.warning("克隆源备份未完成，跳过数据恢复: backup_id=%s", backup_id)
            await _mark_clone_restore_failed(
                deploy_id,
                "源智能体备份未完成，副本已创建但没有恢复任何数据（技能、记忆、配置均为空），"
                f"请删除后重新克隆。backup_id={backup_id}",
            )
            return

        try:
            from app.services import storage_service
            data = await storage_service.download_raw(backup.storage_key)

            snapshot = json.loads(backup.config_snapshot) if backup.config_snapshot else {}
            # 副本是独占还是客居由默认载体策略决定，与源无关。独占源 → 客居副本
            # 这一组合下整包解压会覆盖宿主的 config.json 与凭证，plan 会把它降级
            # 成「只搬源自己的工作区」（见 _RestorePlan）
            plan = _restore_plan_for(snapshot, new_inst)

            if new_inst.compute_provider == "docker":
                await _restore_docker_data(new_inst, db, data, plan)
            else:
                await _restore_k8s_data(new_inst, db, data, plan)
        except Exception as e:
            logger.exception("克隆数据恢复失败: new_instance=%s", ctx.instance_id)
            await _mark_clone_restore_failed(
                deploy_id,
                f"副本已创建但数据恢复失败，技能与记忆没有复制过来，请删除后重新克隆：{e}",
            )
            return

        # 技能安装记录只存 DB，恢复带不过去；必须等部署管道装完内置/模板技能再补差集，
        # 否则会和管道的安装撞上 uq_instance_skill_active
        await _copy_installed_skills(backup.instance_id, new_inst.id, db)

        # 恢复覆盖了副本部署时生成的配置，先把源实例身份剥掉再重启，
        # 否则副本会带着源实例的令牌与渠道凭证起来
        await _reset_cloned_runtime_identity(new_inst, db)
        await _restart_runtime_after_restore(new_inst, db)

    logger.info("克隆完成: source_backup=%s new_instance=%s", backup_id, ctx.instance_id)


async def _mark_clone_restore_failed(deploy_id: str, message: str) -> None:
    """把克隆恢复阶段的失败写回部署记录，让用户在部署详情里看得见。

    恢复发生在部署管道跑完之后，SSE 那时已经推过「部署成功」并结束了，光记日志的话
    用户拿到的是一个看起来正常、实际内容为空的副本。这里只改部署记录，不动实例状态、
    也不软删实例：容器确实起来了，删不删由用户决定。
    """
    from app.core.deps import async_session_factory

    try:
        async with async_session_factory() as db:
            record = (await db.execute(
                select(DeployRecord).where(
                    DeployRecord.id == deploy_id, DeployRecord.deleted_at.is_(None),
                )
            )).scalar_one_or_none()
            if record is None:
                logger.warning("克隆恢复失败但部署记录不存在: deploy_id=%s", deploy_id)
                return
            record.status = DeployStatus.failed
            record.message = message[:500]
            record.finished_at = datetime.now(timezone.utc)
            await db.commit()
    except Exception:
        logger.exception("回写克隆恢复失败状态时出错: deploy_id=%s", deploy_id)


async def _copy_installed_skills(
    source_id: str, target_id: str, db: AsyncSession,
) -> None:
    """把源实例已装的技能补到副本上（只补部署管道没装的差集）。

    技能产物（技能文件等）随备份恢复已经在副本的工作目录里了，缺的只是 DB 记录，
    所以这里不走 install 流程重装，直接补记录，避免二次写文件覆盖恢复的内容。
    只取 installed：安装中/失败的记录带过去只会让副本的技能列表出现假状态。
    usage_count 属于源实例自己的使用统计，副本从零开始。
    失败只记日志，不阻断克隆——副本已经部署出来了。
    """
    from app.models.base import not_deleted
    from app.models.skill import InstanceSkill, InstanceSkillStatus

    try:
        existing = set((await db.execute(
            select(InstanceSkill.skill_id).where(
                InstanceSkill.instance_id == target_id,
                not_deleted(InstanceSkill),
            )
        )).scalars().all())

        rows = (await db.execute(
            select(InstanceSkill).where(
                InstanceSkill.instance_id == source_id,
                InstanceSkill.status == InstanceSkillStatus.installed,
                not_deleted(InstanceSkill),
            )
        )).scalars().all()

        copied = 0
        for row in rows:
            if row.skill_id in existing:
                continue
            db.add(InstanceSkill(
                instance_id=target_id,
                skill_id=row.skill_id,
                status=InstanceSkillStatus.installed,
                installed_version=row.installed_version,
                learning_output=row.learning_output,
                config_snapshot=row.config_snapshot,
                installed_at=row.installed_at,
            ))
            copied += 1
        await db.commit()
        logger.info(
            "克隆技能记录已补齐: source=%s target=%s copied=%d/%d",
            source_id, target_id, copied, len(rows),
        )
    except Exception:
        await db.rollback()
        logger.exception("克隆补齐技能记录失败: source=%s target=%s", source_id, target_id)


async def _wait_for_backup(backup_id: str, timeout: int = 600) -> InstanceBackup | None:
    from app.core.deps import async_session_factory
    elapsed = 0
    while elapsed < timeout:
        async with async_session_factory() as db:
            backup = (await db.execute(
                select(InstanceBackup).where(InstanceBackup.id == backup_id)
            )).scalar_one_or_none()
            if backup and backup.status in (BackupStatus.completed, BackupStatus.failed):
                return backup
        await asyncio.sleep(2)
        elapsed += 2
    return None


# ── Helpers ───────────────────────────────────────────────

async def _load_instance(
    instance_id: str, db: AsyncSession,
) -> Instance:
    result = await db.execute(
        select(Instance).where(Instance.id == instance_id, Instance.deleted_at.is_(None))
    )
    instance = result.scalar_one_or_none()
    if not instance:
        raise NotFoundError("实例不存在", message_key="errors.instance.not_found")
    return instance


async def _find_pod(k8s, namespace: str, name: str) -> str:
    pods = await k8s.core.list_namespaced_pod(namespace, label_selector=f"app.kubernetes.io/name={name}")
    for pod in pods.items:
        if pod.status.phase == "Running":
            return pod.metadata.name
    raise BadRequestError(
        message=f"未找到运行中的 Pod: {namespace}/{name}",
        message_key="errors.backup.no_running_pod",
    )
