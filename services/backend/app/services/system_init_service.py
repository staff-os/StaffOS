"""首启初始化编排服务。"""

import asyncio
import logging
import sys

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.schemas.system_init import SystemInitRequest, SystemInitResult
from app.services import config_service

logger = logging.getLogger(__name__)

INIT_FLAG_KEY = "system_initialized"


async def is_initialized(db: AsyncSession) -> bool:
    return (await config_service.get_config(INIT_FLAG_KEY, db)) == "true"


async def _docker_available() -> bool:
    """探测 docker compose 是否可用（与 cluster_service 一致）。"""
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker", "compose", "version",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _stdout, _stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
        return proc.returncode == 0
    except (FileNotFoundError, asyncio.TimeoutError, OSError) as exc:
        logger.info("docker 探测失败（视为不可用）: platform=%s err=%s", sys.platform, exc)
        return False


async def get_init_status(db: AsyncSession) -> tuple[bool, bool]:
    """返回 (initialized, docker_available)。"""
    initialized = await is_initialized(db)
    docker_ok = await _docker_available()
    return initialized, docker_ok


async def list_provider_models(
    provider: str, api_key: str, base_url: str | None, api_type: str | None,
) -> list[dict]:
    """登录前向导用：依据用户填写的 provider/key 拉取可选模型列表。

    返回 [{"id": ..., "name": ...}, ...]。失败抛 ValueError，由接口层转成 4xx。
    """
    from app.services.model_catalog_service import fetch_provider_models

    models = await fetch_provider_models(
        provider, api_key, base_url=base_url, api_type=api_type,
    )
    return [{"id": m.id, "name": m.name} for m in models]


async def _get_admin(db: AsyncSession):
    """向导落库时的操作人：种子创建的初始管理员。"""
    from sqlalchemy import select

    from app.models.user import User

    return (await db.execute(
        select(User).where(
            User.username == settings.INIT_ADMIN_ACCOUNT.strip(),
            User.deleted_at.is_(None),
        ).limit(1)
    )).scalar_one_or_none()


async def _save_system_llm_key(req: SystemInitRequest, admin_id: str, db: AsyncSession) -> None:
    """把向导填的这份配置存成系统 LLM Key，并置为系统默认模型。

    向导里选的模型就是「这套系统用哪个模型」的答案，所以除了写 allowed_models
    （供 AgentOS / 工作台模型列表展示），还要落 is_default + default_model ——
    平台内部推理（``llm_internal.resolve_target``）与平台执行器的模型都取这一条，
    不置默认它们就都拿不到模型。
    """
    from sqlalchemy import select

    from app.models.base import not_deleted
    from app.models.org_llm_key import SystemLlmKey

    rows = (await db.execute(
        select(SystemLlmKey).where(not_deleted(SystemLlmKey))
    )).scalars().all()
    existing = next((k for k in rows if k.provider == req.provider), None)

    allowed_models = [req.model] if req.model else None
    if existing is not None:
        existing.api_key = req.api_key
        existing.base_url = req.base_url
        existing.api_type = req.api_type
        existing.is_active = True
        if allowed_models is not None:
            existing.allowed_models = allowed_models
    else:
        existing = SystemLlmKey(
            provider=req.provider,
            label=req.label,
            api_key=req.api_key,
            base_url=req.base_url,
            api_type=req.api_type,
            is_active=True,
            allowed_models=allowed_models,
            created_by=admin_id,
        )
        db.add(existing)

    if req.model:
        # uq_system_llm_keys_default 是普通 Partial Unique Index，Postgres 按语句
        # 逐条校验：必须先清旧默认并 flush，再置新默认，否则两条 UPDATE 会被合成
        # executemany，顺序不保证时先置新默认就撞唯一索引。
        cleared = False
        for k in rows:
            if k is not existing and k.is_default:
                k.is_default = False
                k.default_model = None
                cleared = True
        if cleared:
            await db.flush()
        existing.is_default = True
        existing.default_model = req.model

    await db.commit()


async def run_initialization(req: SystemInitRequest, db: AsyncSession) -> SystemInitResult:
    """执行首启初始化编排。LLM 保存成功即置初始化标志（最低保证）。"""
    result = SystemInitResult(ok=False)

    admin = await _get_admin(db)
    if admin is None:
        result.warnings.append("超管账号缺失，初始化无法继续")
        return result

    # 1. 保存系统 LLM key（失败则整体失败，不置标志）
    try:
        await _save_system_llm_key(req, admin.id, db)
        result.llm_saved = True
    except Exception as exc:
        logger.warning("初始化：保存 LLM key 失败: %s", exc, exc_info=True)
        result.warnings.append(f"保存 LLM 配置失败：{exc}")
        return result

    # 2. 建 local-docker 集群（降级）
    docker_cluster_id: str | None = None
    if await _docker_available():
        try:
            from sqlalchemy import select

            from app.models.cluster import Cluster
            from app.schemas.cluster import ClusterCreate
            from app.services import cluster_service

            existing_docker = (await db.execute(
                select(Cluster).where(
                    Cluster.compute_provider == "docker",
                    Cluster.deleted_at.is_(None),
                ).limit(1)
            )).scalar_one_or_none()
            if existing_docker is not None:
                docker_cluster_id = existing_docker.id
            else:
                info = await cluster_service.create_cluster(
                    ClusterCreate(name="local-docker", compute_provider="docker"),
                    admin, db,
                )
                docker_cluster_id = info.id
                result.cluster_created = True
        except Exception as exc:
            logger.warning("初始化：建 docker 集群失败: %s", exc, exc_info=True)
            result.warnings.append(f"创建 local-docker 集群失败：{exc}")
    else:
        result.warnings.append("Docker 运行环境不可用，已跳过集群与 AI 员工部署，可稍后在控制台手动创建")

    # 3. 下发内置智能体（开箱即用的那批 AI 员工）
    #    挂后台任务：宿主容器要拉镜像、要启动，整条链路分钟级，不能占着
    #    用户的初始化请求。失败与进度都在日志里，启动自愈还会再补一次。
    if docker_cluster_id:
        try:
            from app.services import builtin_agents

            builtin_agents.schedule_provision_all()
            result.builtin_agents_deploying = True
        except Exception as exc:
            logger.warning("初始化：内置智能体下发未能启动: %s", exc, exc_info=True)
            result.warnings.append(f"内置智能体下发未能启动：{exc}")

    # 4. 置标志自锁
    await config_service.set_config(INIT_FLAG_KEY, "true", db)
    result.ok = True
    return result
