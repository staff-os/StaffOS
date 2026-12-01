"""Instance health checker: periodic background task that probes running instances."""

import asyncio
import json
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.instance import Instance, InstanceStatus
from app.services.runtime.compute.base import ComputeHandle

logger = logging.getLogger(__name__)

INSTANCE_HEALTH_CHECK_INTERVAL = 60  # seconds


class InstanceHealthChecker:
    """Background task: probes all running instances every INSTANCE_HEALTH_CHECK_INTERVAL seconds.

    Delegates health checking to each instance's ComputeProvider via COMPUTE_REGISTRY,
    so adding a new provider automatically enables health checking with zero code changes here.
    """

    def __init__(self, session_factory: async_sessionmaker):
        self._session_factory = session_factory
        self._task: asyncio.Task | None = None

    def start(self):
        self._task = asyncio.create_task(self._loop())
        logger.info("实例健康巡检已启动 (间隔 %ds)", INSTANCE_HEALTH_CHECK_INTERVAL)

    async def stop(self):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            logger.info("实例健康巡检已停止")

    async def _loop(self):
        await asyncio.sleep(15)
        while True:
            try:
                await self._check_all()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("实例健康巡检异常")
            await asyncio.sleep(INSTANCE_HEALTH_CHECK_INTERVAL)

    async def _check_all(self):
        async with self._session_factory() as db:
            result = await db.execute(
                select(Instance).where(
                    Instance.status == InstanceStatus.running,
                    Instance.deleted_at.is_(None),
                )
            )
            instances = result.scalars().all()
            if not instances:
                return

            for inst in instances:
                await self._check_instance(inst, db)

            await db.commit()

    async def _check_instance(self, instance: Instance, db):
        from app.services import shared_host
        from app.services.instance_carrier import is_guest
        from app.services.runtime.registries.compute_registry import COMPUTE_REGISTRY

        if is_guest(instance):
            await self._check_guest(instance, db)
            return

        if shared_host.is_service_managed(instance.slug):
            await self._check_shared_host(instance, db)
            return

        spec = COMPUTE_REGISTRY.get(instance.compute_provider)
        if not spec or not spec.provider:
            return

        handle = self._build_handle(instance)

        if instance.compute_provider == "k8s" and instance.cluster_id:
            from app.models.cluster import Cluster
            cluster = await db.get(Cluster, instance.cluster_id)
            if cluster and cluster.credentials_encrypted:
                handle.extra["credentials_encrypted"] = cluster.credentials_encrypted
            if not handle.extra.get("slug"):
                handle.extra["name"] = instance.name

        try:
            probe = await spec.provider.health_check(handle)
            new_health = await self._soften_in_grace(self._probe_to_health(probe), instance, db)
            self._update_if_changed(instance, new_health)
        except Exception as e:
            logger.warning(
                "实例 %s (%s) 健康检查失败: %s",
                instance.name, instance.compute_provider, e,
            )

    async def _check_shared_host(self, instance: Instance, db):
        """按普通服务对待的共享宿主：只探 HTTP，不碰 docker。

        原来的路径是 provider 的 ``health_check``——先 ``docker inspect`` 看容器在不在，
        再打 ``ingress_domain``。两步都不合适了：容器归编排管，后端不该按容器名找它；
        而 ``ingress_domain`` 是**发布到宿主机上**的地址，后端在容器里未必够得着。

        改成直接探它的服务地址，和探 postgres、llm-proxy 同级。顺带比原来更准：容器
        在跑但引擎卡死时，``inspect`` 会说一切正常，HTTP 探活不会。
        """
        from app.services import shared_host

        probe = await shared_host.probe_alive(instance.slug, instance.runtime or "")
        new_health = await self._soften_in_grace(
            self._probe_to_health(probe), instance, db,
        )
        self._update_if_changed(instance, new_health)

    async def _check_guest(self, instance: Instance, db):
        """客居实例没有自己的容器，探容器只会探到宿主（永远健康）或探空（永远不健康）。

        真正能反映「这个 agent 活着吗」的信号是隧道：agent 启用后 bridge 才会带着
        本实例的 instance_id 连回网关，被停用或崩溃后连接就断。
        """
        from app.services.tunnel import tunnel_adapter

        connected = instance.id in tunnel_adapter.connected_instances
        new_health = await self._soften_in_grace(
            "healthy" if connected else "unhealthy", instance, db,
        )
        self._update_if_changed(instance, new_health)

    @staticmethod
    async def _soften_in_grace(health: str, instance: Instance, db) -> str:
        """部署宽限期内不报 unhealthy，避免刚创建的实例先红一下再变绿。"""
        if health != "unhealthy":
            return health
        from app.services.instance_service import _in_deploy_grace

        return "unknown" if await _in_deploy_grace(instance.id, db) else health

    @staticmethod
    def _build_handle(instance: Instance) -> ComputeHandle:
        advanced = json.loads(instance.advanced_config) if instance.advanced_config else {}
        return ComputeHandle(
            provider=instance.compute_provider,
            instance_id=instance.id,
            namespace=instance.namespace or "",
            endpoint=instance.ingress_domain or "",
            status=instance.status,
            extra={
                "slug": instance.slug,
                "runtime": instance.runtime,
                "compose_path": advanced.get("compose_path", ""),
                "cluster_id": instance.cluster_id,
            },
        )

    @staticmethod
    def _probe_to_health(probe: dict) -> str:
        if probe["healthy"] is True:
            return "healthy"
        if probe["healthy"] is False:
            return "unhealthy"
        return "unknown"

    @staticmethod
    def _update_if_changed(instance: Instance, new_health: str):
        if instance.health_status != new_health:
            old = instance.health_status
            instance.health_status = new_health
            logger.info(
                "实例 %s 健康状态变更: %s -> %s",
                instance.name, old, new_health,
            )
