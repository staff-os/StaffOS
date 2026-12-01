"""Deploy service: precheck, step-by-step deploy, SSE progress push.

部署采用「同步建记录 + 异步执行」两阶段模式：
  1. deploy_instance()  —— 在请求上下文中同步创建 Instance + DeployRecord，立即返回 record.id
  2. execute_deploy_pipeline() —— 通过 asyncio.create_task 在后台执行 K8s 资源创建，
     使用独立的 DB session，通过 EventBus 推送进度供 SSE 消费
"""

import asyncio
import json as _json
import logging
import re as _re
import secrets as _secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse as _urlparse

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.models.cluster import Cluster
from app.models.deploy_record import DeployAction, DeployRecord, DeployStatus
from app.models.instance import Instance, InstanceStatus
from app.models.user import User
from app.schemas.agent_template_spec import AgentTemplateSpec
from app.schemas.deploy import DeployProgress, DeployRequest, PrecheckItem, PrecheckResult
from app.services import instance_gateway_token
from app.services.codex_provider import normalize_selected_models
from app.services.deploy.factory import get_deploy_adapter
from app.services.k8s.client_manager import k8s_manager
from app.services.k8s.event_bus import event_bus
from app.services.k8s.k8s_client import K8sClient
from app.services.k8s.resource_builder import (
    build_configmap,
    build_deployment,
    build_ingress,
    build_labels,
    build_network_policy,
    build_pvc,
    build_resource_quota,
    build_service,
)

logger = logging.getLogger(__name__)


async def _resolve_network_policy_settings(ctx, db) -> dict:
    """解析这次部署的网络策略参数。三层，后者覆盖前者：

    1. **全局** ``system_configs``（``egress_deny_cidrs`` 等五个键）
    2. **实例** ``advanced_config.network.egress``——历史逃生口，逐实例手改
    3. **托管环境** ``config.networking``——见 ``app/schemas/environment.py``

    环境排在最后（优先级最高）是有意的：它是**可复用、可审计的安全声明**，
    而第 2 层是一次性手改。让手改压过声明，等于给策略开了一个逐实例的后门。
    没绑环境的实例走不到第 3 层，行为与本次改动前一字不差。

    **环境只对出口白名单有意见**：``deny_cidrs`` 在白名单模式下只作用于放行段
    内部的抠除，``allow_ports`` 是端口维度、与主机白名单正交，两者仍由前两层决定。
    """
    # 两个都是函数内导入：config_service 与本模块互相引用，模块级 import 会成环。
    from app.services import environment_service
    from app.services.config_service import get_config

    deny_str = await get_config("egress_deny_cidrs", db) or ""
    ports_str = await get_config("egress_allow_ports", db) or ""
    ingress_cidrs_str = await get_config("ingress_allow_cidrs", db) or ""
    # 非空即切到白名单模式：只放行列出的网段，其余一律拒绝。
    # 默认是空，也就是保持原来的黑名单口径，不动存量实例的出口。
    egress_allow_str = await get_config("egress_allow_cidrs", db) or ""

    deny_cidrs = [c.strip() for c in deny_str.split(",") if c.strip()]
    allow_ports = [int(p.strip()) for p in ports_str.split(",") if p.strip()]
    ingress_cidrs = [c.strip() for c in ingress_cidrs_str.split(",") if c.strip()]
    egress_allow_cidrs = [c.strip() for c in egress_allow_str.split(",") if c.strip()]

    if ctx.advanced_config:
        inst_egress = ctx.advanced_config.get("network", {}).get("egress", {})
        if inst_egress.get("deny_cidrs") is not None:
            deny_cidrs = inst_egress["deny_cidrs"]
        if inst_egress.get("allow_ports") is not None:
            allow_ports = inst_egress["allow_ports"]
        if inst_egress.get("allow_cidrs") is not None:
            egress_allow_cidrs = inst_egress["allow_cidrs"]

    instance = (await db.execute(
        select(Instance).where(
            Instance.id == ctx.instance_id,
            Instance.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if instance is not None:
        resolved = await environment_service.resolve_for_instance(instance, db)
        if resolved is not None:
            env, config = resolved
            egress = environment_service.resolve_egress(config)
            if egress is not None:
                egress_allow_cidrs = egress["allow_cidrs"]
                logger.info(
                    "实例 %s 的出口白名单来自托管环境 %s：%s",
                    ctx.instance_id, env.name, egress_allow_cidrs,
                )

    return {
        "deny_cidrs": deny_cidrs,
        "allow_ports": allow_ports,
        "ingress_cidrs": ingress_cidrs,
        "egress_allow_cidrs": egress_allow_cidrs,
    }


def _collect_platform_host_endpoints() -> list[tuple[str, int]]:
    """从 AGENT_API_BASE_URL / LLM_PROXY_INTERNAL_URL 提取宿主机 IP:Port 列表。

    仅收集 IP 地址（非 K8s Service 域名），用于 NetworkPolicy 放行。
    """
    _default_ports = {"http": 80, "https": 443}
    endpoints: list[tuple[str, int]] = []
    urls = [settings.AGENT_API_BASE_URL, settings.LLM_PROXY_INTERNAL_URL, settings.LLM_PROXY_URL]
    for url in urls:
        if not url:
            continue
        parsed = _urlparse(url)
        host = parsed.hostname or ""
        port = parsed.port
        if port is None:
            port = _default_ports.get((parsed.scheme or "").lower())
        if not host or port is None:
            continue
        parts = host.split(".")
        if all(p.isdigit() for p in parts) and len(parts) == 4:
            endpoints.append((host, port))
    return endpoints


def _rewrite_docker_callback_url(url: str) -> str:
    """Rewrite host callback URLs so Docker Desktop containers can reach the backend."""
    return _re.sub(
        r"(https?://|wss?://)(localhost|127\.0\.0\.1|0\.0\.0\.0|172\.17\.0\.1)(:\d+)?",
        r"\1host.docker.internal\3",
        url,
    )


def _compute_llm_providers(
    llm_configs: list | None, org_active_providers: list[str],
) -> list[str] | None:
    """Merge user-requested providers with org active providers into a snapshot list."""
    providers: set[str] = set(org_active_providers)
    if llm_configs:
        for c in llm_configs:
            providers.add(c.provider)
    return sorted(providers) if providers else None


def _post_deploy_adapter(runtime: str | None):
    """部署后补配置用的适配器，没注册过的引擎返回 None（P2-E-3）。"""
    from app.services.runtime.config_adapter import get_config_adapter

    try:
        return get_config_adapter(runtime or "")
    except ValueError:
        return None


def _should_sync_runtime_llm_config(
    runtime: str,
    has_llm_configs: bool,
    org_active_providers: list[str] | None,
) -> bool:
    """部署后要不要下发一次 LLM 配置（P2-E-3）。

    这里要区分「没注册的引擎」与「注册了但不吃组织级 provider」，所以直接查
    注册表而不是走 spec_of 的兜底。OpenClaw 只在实例自己配了 provider 时才下发
    ——历史行为，这次只是把判断搬到声明上，没有改它。
    """
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY

    spec = RUNTIME_REGISTRY.get(runtime)
    if spec is None:
        return False
    if spec.inherits_org_providers:
        return bool(has_llm_configs or org_active_providers)
    return has_llm_configs


# 正在运行的部署任务引用（deploy_id -> asyncio.Task）
_running_tasks: dict[str, asyncio.Task] = {}


def register_deploy_task(deploy_id: str, task: asyncio.Task) -> None:
    """注册后台部署任务，供取消时使用。"""
    _running_tasks[deploy_id] = task


def _unregister_deploy_task(deploy_id: str) -> None:
    """任务结束后移除引用。"""
    _running_tasks.pop(deploy_id, None)


_bg_tasks: set[asyncio.Task] = set()
_PV_CLEANUP_DELAY = 15
_PV_CLEANUP_RETRIES = 3
_K8S_NAME_MAX = 63
_DEPLOY_NAME_MAX = 35


def _truncate_slug_preserve_suffix(slug: str, max_len: int) -> str:
    """截断 slug 使其不超过 max_len，保留末尾随机后缀段，只截断前面的拼音部分。

    Portal slug 格式: {pinyin-part}-{random_suffix_6chars}
    Admin slug 格式:  {pinyin-part}
    """
    if len(slug) <= max_len:
        return slug

    last_dash = slug.rfind("-")
    suffix = ""
    prefix_part = slug

    if last_dash > 0:
        tail = slug[last_dash + 1:]
        if len(tail) <= 8:
            suffix = slug[last_dash:]
            prefix_part = slug[:last_dash]

    available = max_len - len(suffix)
    if available < 4:
        return slug[:max_len].rstrip("-")

    truncated = prefix_part[:available]
    inner_dash = truncated.rfind("-")
    if inner_dash > available // 2:
        truncated = truncated[:inner_dash]
    truncated = truncated.rstrip("-")

    return truncated + suffix


def _schedule_pv_cleanup(k8s: K8sClient, namespace: str) -> None:
    """Namespace 删除后，延迟清理残留的 Released PV。"""
    async def _run():
        for attempt in range(1, _PV_CLEANUP_RETRIES + 1):
            await asyncio.sleep(_PV_CLEANUP_DELAY)
            try:
                deleted = await k8s.cleanup_released_pvs(namespace)
                if deleted:
                    logger.info("后台清理了 %d 个 Released PV (namespace=%s)", deleted, namespace)
                return
            except Exception as e:
                logger.warning(
                    "后台清理 PV 第 %d 次失败 (namespace=%s): %s",
                    attempt, namespace, e,
                )

    task = asyncio.create_task(_run())
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)

async def cancel_deploy(deploy_id: str) -> str:
    """立即取消部署：清理 K8s namespace + 更新 DB + 杀掉后台协程。

    Returns: 操作结果描述
    """
    from app.core.deps import async_session_factory

    async with async_session_factory() as db:
        # 1. 查部署记录 + 实例
        rec_result = await db.execute(
            select(DeployRecord).where(
                DeployRecord.id == deploy_id,
                DeployRecord.deleted_at.is_(None),
            )
        )
        record = rec_result.scalar_one_or_none()
        if not record:
            return "部署记录不存在"
        if record.status != DeployStatus.running:
            return f"部署已结束（状态: {record.status}）"

        inst_result = await db.execute(
            select(Instance).where(
                Instance.id == record.instance_id,
                Instance.deleted_at.is_(None),
            )
        )
        instance = inst_result.scalar_one_or_none()
        if not instance:
            return "实例记录不存在"

        # 2. 先杀后台协程（防止它继续操作 K8s / DB）
        task = _running_tasks.pop(deploy_id, None)
        if task and not task.done():
            task.cancel()

        # 3. 清理资源（K8s namespace 或 Docker container）
        ns_cleaned = False
        cluster = None
        try:
            if instance.compute_provider == "docker":
                from app.services.runtime.compute.base import ComputeHandle
                from app.services.runtime.registries.compute_registry import COMPUTE_REGISTRY
                docker_spec = COMPUTE_REGISTRY.get("docker")
                if docker_spec and docker_spec.provider:
                    adv = _json.loads(instance.advanced_config) if instance.advanced_config else {}
                    handle = ComputeHandle(
                        provider="docker", instance_id=instance.id,
                        namespace=instance.namespace, endpoint=instance.ingress_domain or "",
                        status=instance.status,
                        extra={"compose_path": adv.get("compose_path", ""), "slug": instance.slug},
                    )
                    await docker_spec.provider.destroy_instance(handle)
                    ns_cleaned = True
                    logger.info("取消部署，已清理 Docker 容器: %s", instance.slug)
            else:
                cluster_result = await db.execute(
                    select(Cluster).where(
                        Cluster.id == instance.cluster_id,
                        Cluster.deleted_at.is_(None),
                    )
                )
                cluster = cluster_result.scalar_one_or_none()
                if cluster and cluster.is_k8s and cluster.credentials_encrypted:
                    from app.services.runtime.registries.compute_registry import require_k8s_client
                    k8s = await require_k8s_client(cluster)
                    await k8s.core.delete_namespace(instance.namespace)
                    ns_cleaned = True
                    logger.info("取消部署，已清理命名空间: %s", instance.namespace)
                    _schedule_pv_cleanup(k8s, instance.namespace)
        except Exception:
            logger.warning("取消部署，清理资源失败: %s", instance.namespace)

        if cluster and cluster.proxy_endpoint:
            try:
                from app.services.k8s.client_manager import GATEWAY_NS
                gateway_api = await k8s_manager.get_gateway_client()
                gateway_k8s = K8sClient(gateway_api)
                k8s_name = instance.slug or instance.name
                await gateway_k8s.networking.delete_namespaced_ingress(
                    f"proxy-{k8s_name}", GATEWAY_NS,
                )
                logger.info("取消部署，已清理网关代理 Ingress: proxy-%s", k8s_name)
            except Exception:
                logger.warning("取消部署，清理网关代理 Ingress proxy-%s 失败", instance.slug or instance.name)

        # 4. 更新 DB：标记失败 + 软删除
        record.status = DeployStatus.failed
        record.message = "用户手动取消部署"
        record.finished_at = datetime.now(timezone.utc)
        instance.soft_delete()
        await db.execute(
            update(DeployRecord)
            .where(DeployRecord.instance_id == instance.id, DeployRecord.deleted_at.is_(None))
            .values(deleted_at=func.now())
        )
        await db.commit()
        logger.info("取消部署完成: deploy_id=%s, instance=%s", deploy_id, instance.name)

    # 5. 推 SSE 事件通知前端
    event_bus.publish(
        "deploy_progress",
        DeployProgress(
            deploy_id=deploy_id,
            step=len(DEPLOY_STEPS_BASE),
            total_steps=len(DEPLOY_STEPS_BASE),
            current_step="已取消",
            status="failed",
            message=f"部署已取消{'，命名空间已清理' if ns_cleaned else ''}",
            percent=100,
        ).model_dump(),
    )

    return "已取消" + ("，命名空间已清理" if ns_cleaned else "")


DEPLOY_STEPS_BASE = [
    "预检",
    "创建命名空间",
    "创建 ConfigMap",
    "创建 PVC",
    "创建 Deployment",
    "创建 Service",
    "创建 Ingress（自动路由）",
    "配置网络策略",
    "等待 Deployment 就绪",
]


async def precheck(req: DeployRequest, db: AsyncSession) -> PrecheckResult:
    """Run pre-deploy checks."""
    items: list[PrecheckItem] = []

    # Check cluster exists
    result = await db.execute(
        select(Cluster).where(Cluster.id == req.cluster_id, Cluster.deleted_at.is_(None))
    )
    cluster = result.scalar_one_or_none()
    if not cluster:
        items.append(PrecheckItem(name="集群", status="fail", message="集群不存在"))
        return PrecheckResult(passed=False, items=items)
    items.append(PrecheckItem(name="集群", status="pass", message=f"集群 {cluster.name} 可用"))

    if cluster.compute_provider == "docker":
        try:
            proc = await asyncio.create_subprocess_exec(
                "docker", "compose", "version",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
            if proc.returncode == 0:
                items.append(PrecheckItem(name="Docker", status="pass", message=stdout.decode().strip()))
            else:
                err_text = stderr.decode().strip()
                if "permission denied" in err_text.lower() or "connect" in err_text.lower():
                    err_text = "无法连接 Docker daemon，请确认 Docker socket 已挂载（/var/run/docker.sock）"
                items.append(PrecheckItem(name="Docker", status="fail", message=err_text or "Docker Compose 不可用"))
                return PrecheckResult(passed=False, items=items)
        except FileNotFoundError:
            items.append(PrecheckItem(name="Docker", status="fail", message="Docker CLI 未安装"))
            return PrecheckResult(passed=False, items=items)
        except asyncio.TimeoutError:
            items.append(PrecheckItem(name="Docker", status="fail", message="Docker 环境检查超时"))
            return PrecheckResult(passed=False, items=items)
        except Exception:
            items.append(PrecheckItem(name="Docker", status="fail", message="Docker 环境检查失败"))
            return PrecheckResult(passed=False, items=items)
    else:
        if cluster.status != "connected":
            items.append(PrecheckItem(name="连接", status="fail", message="集群未连接"))
            return PrecheckResult(passed=False, items=items)
        items.append(PrecheckItem(name="连接", status="pass", message="集群已连接"))

    # Check name uniqueness（仅检查未删除的实例，已删除的名称可复用）
    existing = await db.execute(
        select(Instance).where(Instance.name == req.name, Instance.deleted_at.is_(None))
    )
    if existing.scalar_one_or_none():
        items.append(PrecheckItem(name="名称", status="fail", message=f"实例名 '{req.name}' 已存在"))
        return PrecheckResult(passed=False, items=items)
    items.append(PrecheckItem(name="名称", status="pass", message="实例名可用"))

    # Image version — fall back to catalog default when not specified
    if not req.image_version:
        from app.services import engine_version_service
        default_ev = await engine_version_service.get_default(req.runtime, db)
        if default_ev:
            req.image_version = default_ev.image_tag
        else:
            items.append(PrecheckItem(
                name="镜像", status="fail",
                message="未指定镜像版本且管理员未设置默认版本，请联系管理员在引擎版本管理中发布并设置默认版本",
            ))
            return PrecheckResult(passed=False, items=items)
    items.append(PrecheckItem(name="镜像", status="pass", message=f"镜像版本: {req.image_version}"))

    passed = all(item.status != "fail" for item in items)
    return PrecheckResult(passed=passed, items=items)


@dataclass
class _DeployContext:
    """后台部署管道所需的上下文（避免跨 session 传递 ORM 对象）。"""

    record_id: str
    instance_id: str
    cluster_id: str
    name: str
    namespace: str
    image_version: str
    replicas: int
    cpu_request: str
    cpu_limit: str
    mem_request: str
    mem_limit: str
    storage_class: str | None
    storage_size: str
    quota_cpu: str
    quota_mem: str
    env_vars: dict | None
    advanced_config: dict | None
    proxy_endpoint: str | None = None
    api_server_url: str | None = None
    org_id: str | None = None
    has_llm_configs: bool = False
    should_sync_runtime_llm_config: bool = False
    template_id: str | None = None
    template_skill_slugs: list[str] | None = None
    # AgentTemplate Spec v1，用于在技能装完、实例重启之后下发人设/MCP/知识库
    template_spec: AgentTemplateSpec | None = None
    builtin_skill_slugs: list[str] | None = None
    compute_provider: str = "k8s"
    runtime: str = "openclaw"
    pvc_access_mode: str | None = None
    # 重新部署：强制重新拉取镜像。引擎镜像的 tag 跟的是上游版本，bridge 之类的
    # 平台侧代码改了 tag 照旧，不强制拉就一直跑着旧镜像。
    force_pull: bool = False
    # 这条管道是首次部署还是在动一个已有实例。失败处置完全不同：首次部署失败
    # 清掉建到一半的实例，重建/升级失败只能标失败——实例是用户的，数据还在。
    action: DeployAction = DeployAction.deploy
    # ── attach 模式（客居在别人的容器里）────────────────────────
    # 非空即走 _execute_via_attach：不建容器，只在宿主引擎里加一个 agent。
    host_instance_id: str | None = None
    agent_key: str = "default"
    agent_name: str = ""
    agent_description: str = ""
    # 客居实例自己的隧道身份，attach 时逐 agent 写进 agent.json
    tunnel_token: str = ""
    api_url: str = ""
    tunnel_url: str = ""


def _parse_published_host_ports(ps_output: str) -> set[int]:
    """从 `docker ps --format '{{.Ports}}'` 输出解析已发布的宿主机端口。

    端口列形如 `0.0.0.0:13001->3000/tcp, :::13001->3000/tcp`，
    取 `:<host_port>->` 中的 host_port。未发布映射与空行忽略。
    """
    ports: set[int] = set()
    for match in _re.finditer(r":(\d+)->", ps_output or ""):
        try:
            ports.add(int(match.group(1)))
        except ValueError:
            pass
    return ports


async def _docker_published_host_ports() -> set[int]:
    """列出宿主机上 docker 容器已发布的端口。

    用于 Docker 部署分配宿主端口时排除实际被占用的端口（含不在本平台
    数据库内的残留容器），避免端口冲突导致部署失败。探测失败返回空集（非致命）。
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker", "ps", "--format", "{{.Ports}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
        if proc.returncode != 0:
            return set()
        return _parse_published_host_ports(stdout.decode(errors="ignore"))
    except (FileNotFoundError, asyncio.TimeoutError, OSError) as exc:
        logger.warning("探测 docker 已发布端口失败（非致命）: %s", exc)
        return set()


async def _persist_instance_provider_configs(
    db: AsyncSession, instance_id: str, llm_configs: list | None,
) -> None:
    """把请求里的 provider 选择落到 InstanceProviderConfig。"""
    if not llm_configs:
        return
    from app.models.instance_provider_config import InstanceProviderConfig

    for item in llm_configs:
        selected_models = normalize_selected_models(item.provider, item.selected_models)
        if item.key_source == "personal" or selected_models or item.base_url or item.api_type:
            db.add(InstanceProviderConfig(
                instance_id=instance_id,
                provider=item.provider,
                key_source=item.key_source,
                selected_models=selected_models,
                base_url=item.base_url,
                api_type=item.api_type,
                is_default=item.is_default,
            ))
    await db.commit()
    logger.info(
        "已保存实例 provider 配置: instance=%s providers=%s",
        instance_id, [c.provider for c in llm_configs],
    )


async def _resolve_template_payload(
    db: AsyncSession, template_id: str | None,
) -> tuple[list[str] | None, AgentTemplateSpec | None]:
    """解析模板携带的技能清单与 Spec。旧版模板没有 spec，返回 None 让管道跳过该阶段。"""
    if not template_id:
        return None, None
    from app.services.agent_template_service import load_spec_by_template_id
    from app.services.instance_template_service import get_template_skill_slugs

    return (
        await get_template_skill_slugs(db, template_id),
        await load_spec_by_template_id(db, template_id),
    )


async def _create_deploy_record(
    db: AsyncSession, instance_id: str, image_version: str, user_id: str,
) -> DeployRecord:
    max_rev = await db.execute(
        select(func.coalesce(func.max(DeployRecord.revision), 0)).where(
            DeployRecord.instance_id == instance_id, DeployRecord.deleted_at.is_(None)
        )
    )
    next_rev = max_rev.scalar() + 1

    record = DeployRecord(
        instance_id=instance_id,
        revision=next_rev,
        action=DeployAction.deploy,
        image_version=image_version,
        status=DeployStatus.running,
        triggered_by=user_id,
        started_at=datetime.now(timezone.utc),
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)
    return record


async def _resolve_carrier_host(req: DeployRequest, db: AsyncSession) -> Instance | None:
    """决定这次部署是挂进共享宿主还是独占一个容器。返回宿主，None 表示独占。

    决策集中在这里而不是散在各个调用方：建实例的入口有六七处（门户、管理端、
    克隆、工作区模板、内置下发、平台执行器），逐个改必然漏，漏掉的那个会安静地
    继续起独占容器。反过来，必须独占的少数几处显式传 ``dedicated=True`` 声明，
    比默认独占再逐个开通更不容易出错。

    ``req.host_instance_id`` 非空时不会走到这里——那是指名道姓的 attach。
    """
    from app.services.instance_carrier import SHARED_HOST_RUNTIMES, pick_shared_host

    must_attach = req.dedicated is False

    if req.dedicated:
        return None

    if req.runtime not in SHARED_HOST_RUNTIMES:
        # openclaw / hermes 一个容器只跑一个 agent，挂客居进去没有隔离可言
        if must_attach:
            raise BadRequestError(
                message=f"{req.runtime} 引擎不支持多智能体共享容器，请改用独占容器",
                message_key="errors.instance.runtime_not_shareable",
            )
        return None

    if not must_attach and not settings.SHARED_HOST_DEFAULT_ATTACH:
        return None

    host = await pick_shared_host(db)
    if host is None:
        if must_attach:
            raise ConflictError(
                message="当前没有可接客的共享宿主，请稍后重试或改用独占容器",
                message_key="errors.instance.no_shared_host",
            )
        # 回落而不是报错：宿主还在拉镜像、或被删了还没自愈的窗口期里，用户仍然
        # 建得出实例。代价是这一个走了独占容器，比「建不了」好接受得多。
        logger.warning(
            "默认 attach 未生效：没有可接客的共享宿主，实例 %s 回落为独占容器",
            req.slug or req.name,
        )
        return None
    return host


async def _apply_environment_to_request(req: DeployRequest, db: AsyncSession) -> None:
    """把托管环境的声明写进部署请求。没绑环境就什么都不做。

    **覆盖而不是填默认**：``DeployRequest`` 的算力字段都有默认值，服务层分不出
    「调用方传了 500m」和「默认就是 500m」，所以「只填空」这个语义根本落不了地。
    环境声明的字段一律覆盖——这也符合它的定位：可复用、可审计的声明，压过一次性入参。

    唯一的例外是 ``dedicated``。显式传 ``dedicated=True`` 的那几处（共享宿主自身、
    平台执行器）是硬约束，把它们改成客居会直接起不来；所以环境的 ``isolation``
    只在调用方没表态时生效。

    自托管环境（``type: self_hosted``）没有 compute 段，这里不动请求的任何字段——
    那种环境的算力在客户自己的机器上，平台不申请也不回收。
    """
    from app.services import environment_service, spec_preset_service

    if not req.environment_id:
        return

    env = await environment_service.assert_assignable(req.environment_id, db)
    config = environment_service.parse_environment_config(env)
    compute = environment_service.resolve_compute(config)
    if compute is None:
        return

    if compute["cluster_id"]:
        req.cluster_id = compute["cluster_id"]
    req.storage_size = compute["storage_size"]

    preset = await spec_preset_service.resolve_preset(compute["spec_key"], db)
    if preset is None:
        # 档位被管理员删掉了。不猜、不兜底成某个固定值——请求里带的规格继续生效，
        # 记一行日志让这件事看得见。悄悄换成 small 会让人以为环境生效了。
        logger.warning(
            "托管环境 %s 声明的规格档位 %s 不存在，本次部署沿用请求里的规格",
            env.name, compute["spec_key"],
        )
    else:
        req.cpu_request = preset.cpu_request
        req.cpu_limit = preset.cpu_limit
        req.mem_request = preset.mem_request
        req.mem_limit = preset.mem_limit
        req.quota_cpu = preset.quota_cpu
        req.quota_mem = preset.quota_mem

    if req.dedicated is None:
        req.dedicated = compute["isolation"] == "isolated"

    logger.info(
        "实例 %s 套用托管环境 %s：spec=%s storage=%s isolation=%s",
        req.slug or req.name, env.name,
        compute["spec_key"], compute["storage_size"], compute["isolation"],
    )


async def deploy_instance(
    req: DeployRequest, user: User, db: AsyncSession, org_id: str | None = None,
    project_id: str | None = None,
) -> tuple[str, _DeployContext]:
    """
    同步阶段：创建 Instance + DeployRecord，立即返回 record.id。
    不执行任何 K8s 操作，由调用方用 asyncio.create_task 启动后台管道。
    """
    # 环境要在挑宿主之前套用：它的 isolation 决定这次是客居还是独占。
    await _apply_environment_to_request(req, db)

    host_id = req.host_instance_id
    if not host_id:
        host = await _resolve_carrier_host(req, db)
        host_id = host.id if host else None
    if host_id:
        return await _deploy_instance_attached(req, user, db, project_id, host_id)

    adapter = get_deploy_adapter()
    effective_cluster_id, org = await adapter.resolve_cluster(
        req.cluster_id, db, org_id,
        cpu_limit=req.cpu_limit,
        mem_limit=req.mem_limit,
        storage_size=req.storage_size,
    )

    # 校验集群
    result = await db.execute(
        select(Cluster).where(Cluster.id == effective_cluster_id, Cluster.deleted_at.is_(None))
    )
    cluster = result.scalar_one_or_none()
    if not cluster:
        raise NotFoundError("集群不存在")

    # slug: 前端显式传入，或从 name 自动生成（兼容管理端不传 slug 的情况）
    slug = req.slug
    if not slug:
        slug = _re.sub(r"[^a-z0-9-]", "-", req.name.lower()).strip("-")
        slug = _re.sub(r"-{2,}", "-", slug) or "instance"
    if slug and slug[0].isdigit():
        slug = f"i-{slug}"

    # namespace: adapter 决定命名格式，K8s 限制 63 字符
    auto_ns = adapter.build_namespace(slug, org)
    max_slug_len = min(_K8S_NAME_MAX - (len(auto_ns) - len(slug)), _DEPLOY_NAME_MAX)
    if len(slug) > max_slug_len:
        original_slug = slug
        slug = _truncate_slug_preserve_suffix(slug, max_slug_len)
        auto_ns = adapter.build_namespace(slug, org)
        logger.info("slug 截断: %s -> %s (max_slug_len=%d)", original_slug, slug, max_slug_len)

    namespace = req.namespace or auto_ns

    is_docker = cluster.compute_provider == "docker"

    # Docker: 分配宿主机端口
    docker_host_port: int | None = None
    if is_docker:
        from app.services.docker_constants import DOCKER_BASE_PORT
        used_ports: set[int] = set()
        port_result = await db.execute(
            select(Instance.env_vars).where(
                Instance.compute_provider == "docker",
                Instance.deleted_at.is_(None),
            )
        )
        for row in port_result.scalars().all():
            if row:
                try:
                    ev = _json.loads(row)
                    p = ev.get("DOCKER_HOST_PORT")
                    if p:
                        used_ports.add(int(p))
                except (ValueError, TypeError):
                    pass
        # 同时排除宿主机上实际已发布的端口（含不在本库内的残留容器），避免端口冲突
        used_ports |= await _docker_published_host_ports()
        docker_host_port = DOCKER_BASE_PORT
        while docker_host_port in used_ports:
            docker_host_port += 1
        namespace = f"docker-{slug}"

    if not is_docker:
        _parsed = _urlparse(settings.AGENT_API_BASE_URL or "")
        if _parsed.hostname in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
            raise BadRequestError(
                message="AGENT_API_BASE_URL 当前为 localhost，K8s 集群中的 AI 员工无法通过此地址连接后端。"
                        "请在后端 .env 中将 AGENT_API_BASE_URL 设置为 K8s Pod 可以访问的外部地址后重启后端。",
                message_key="errors.deploy.localhost_not_reachable",
            )

        from app.services.config_service import get_config
        _ingress_domain = await get_config("ingress_base_domain", db)
        if not _ingress_domain:
            raise BadRequestError(
                message="K8s 部署需要配置访问域名（ingress_base_domain），"
                        "否则 AI 员工将无法通过浏览器访问 Web UI。"
                        "请在系统设置中配置后再部署。",
                message_key="errors.deploy.ingress_base_domain_required",
            )

    from app.models.org_llm_key import SystemLlmKey
    sys_prov_result = await db.execute(
        select(SystemLlmKey.provider).where(
            SystemLlmKey.is_active.is_(True),
            SystemLlmKey.deleted_at.is_(None),
        )
    )
    org_active_providers = [r[0] for r in sys_prov_result.all()]
    has_llm_configs = bool(req.llm_configs)
    should_sync_runtime_llm_config = _should_sync_runtime_llm_config(
        req.runtime,
        has_llm_configs,
        org_active_providers,
    )

    env_vars = dict(req.env_vars) if req.env_vars else {}
    gateway_token = env_vars.get("GATEWAY_TOKEN") or env_vars.get("OPENCLAW_GATEWAY_TOKEN")
    if not gateway_token:
        gateway_token = _secrets.token_hex(24)
    env_vars["GATEWAY_TOKEN"] = gateway_token
    env_vars["OPENCLAW_GATEWAY_TOKEN"] = gateway_token
    env_vars["STAFFOS_TOKEN"] = gateway_token

    api_url = settings.AGENT_API_BASE_URL
    tunnel_url = settings.TUNNEL_BASE_URL
    if is_docker:
        api_url = _rewrite_docker_callback_url(api_url)
        if tunnel_url:
            tunnel_url = _rewrite_docker_callback_url(tunnel_url)

    env_vars.setdefault("STAFFOS_API_URL", api_url)
    if tunnel_url:
        env_vars.setdefault("STAFFOS_TUNNEL_URL", tunnel_url)

    if docker_host_port is not None:
        env_vars["DOCKER_HOST_PORT"] = str(docker_host_port)

    # 项目归属：实例必须落在某个项目下，未指定时回落默认项目
    from app.services import project_service
    effective_project_id = await project_service.resolve_project_id(
        db, user, project_id,
    )

    # 创建实例记录
    instance = Instance(
        name=req.name,
        slug=slug,
        cluster_id=cluster.id,
        namespace=namespace,
        image_version=req.image_version,
        replicas=req.replicas,
        cpu_request=req.cpu_request,
        cpu_limit=req.cpu_limit,
        mem_request=req.mem_request,
        mem_limit=req.mem_limit,
        service_type="ClusterIP" if not is_docker else "docker",
        ingress_domain=f"{settings.DOCKER_INSTANCE_HOST or 'localhost'}:{docker_host_port}" if is_docker else None,
        compute_provider="docker" if is_docker else "k8s",
        proxy_token=gateway_token,
        **instance_gateway_token.issue_fields(),
        env_vars=_json.dumps(env_vars),
        advanced_config=_json.dumps(req.advanced_config) if req.advanced_config else None,
        llm_providers=_compute_llm_providers(req.llm_configs, org_active_providers),
        storage_class=req.storage_class,
        storage_size=req.storage_size,
        runtime=req.runtime,
        environment_id=req.environment_id,
        status=InstanceStatus.deploying,
        created_by=user.id,
        project_id=effective_project_id,
    )
    db.add(instance)
    await db.commit()
    await db.refresh(instance)

    env_vars["STAFFOS_INSTANCE_ID"] = str(instance.id)
    instance.env_vars = _json.dumps(env_vars)
    await db.commit()

    from app.models.instance_member import InstanceMember, InstanceRole
    db.add(InstanceMember(
        instance_id=instance.id, user_id=user.id, role=InstanceRole.admin,
    ))
    await db.commit()

    await _persist_instance_provider_configs(db, instance.id, req.llm_configs)

    template_skill_slugs, template_spec = await _resolve_template_payload(db, req.template_id)

    record = await _create_deploy_record(db, instance.id, req.image_version, user.id)

    return record.id, _DeployContext(
        record_id=record.id,
        instance_id=instance.id,
        cluster_id=cluster.id,
        name=slug,
        namespace=namespace,
        image_version=req.image_version,
        replicas=req.replicas,
        cpu_request=req.cpu_request,
        cpu_limit=req.cpu_limit,
        mem_request=req.mem_request,
        mem_limit=req.mem_limit,
        storage_class=req.storage_class,
        storage_size=req.storage_size,
        quota_cpu=req.quota_cpu,
        quota_mem=req.quota_mem,
        env_vars=env_vars,
        advanced_config=req.advanced_config,
        proxy_endpoint=cluster.proxy_endpoint,
        api_server_url=cluster.api_server_url,
        org_id=org_id,
        has_llm_configs=has_llm_configs,
        should_sync_runtime_llm_config=should_sync_runtime_llm_config,
        template_id=req.template_id,
        template_skill_slugs=template_skill_slugs,
        template_spec=template_spec,
        compute_provider=instance.compute_provider,
        runtime=instance.runtime,
        pvc_access_mode=req.pvc_access_mode,
    )


def _agent_key_from_slug(slug: str) -> str:
    """把实例 slug 收敛成合法的 agent_key。

    QwenPaw 的约束（config.py:validate_agent_id）：2–64 字符、首尾字母数字、
    中间只允许 ``_`` 与 ``-``，且 ``default`` 是保留字。slug 已经是小写连字符
    形式，绝大多数情况原样可用，这里只兜住边界。
    """
    from app.services.runtime.registries.runtime_registry import (
        DEFAULT_AGENT_KEY,
        is_valid_agent_key,
    )

    key = (slug or "").strip("-_")[:64].strip("-_")
    if key == DEFAULT_AGENT_KEY:
        # default 是宿主自己那个 agent 的名字，客居抢不得
        key = f"{key}-1"
    if not is_valid_agent_key(key):
        key = f"a-{_secrets.token_hex(4)}"
    return key


async def _deploy_instance_attached(
    req: DeployRequest, user: User, db: AsyncSession, project_id: str | None,
    host_instance_id: str,
) -> tuple[str, _DeployContext]:
    """attach 模式的同步阶段：只建 Instance 行，不碰任何容器资源。

    与独占部署的区别在于「这一行不代表一个容器」：cluster / namespace /
    compute_provider / 镜像版本全部照抄宿主（容器定位要用），而 replicas、
    cpu/mem、storage 一律置 0 —— 客居不额外占资源，配额统计里再算一遍就是重复
    计费。真正把 agent 拉起来的是 _execute_via_attach。

    *host_instance_id* 要么是调用方指名的，要么是 :func:`_resolve_carrier_host`
    挑出来的，两条来源在这里不作区分。
    """
    from app.services.instance_carrier import (
        allocate_agent_key,
        assert_agent_key_free,
        assert_can_host,
    )

    host_result = await db.execute(
        select(Instance).where(
            Instance.id == host_instance_id, Instance.deleted_at.is_(None),
        )
    )
    host = host_result.scalar_one_or_none()
    if not host:
        raise NotFoundError("宿主实例不存在")
    await assert_can_host(host, db)

    slug = req.slug
    if not slug:
        slug = _re.sub(r"[^a-z0-9-]", "-", req.name.lower()).strip("-")
        slug = _re.sub(r"-{2,}", "-", slug) or "instance"
    if slug and slug[0].isdigit():
        slug = f"i-{slug}"
    slug = slug[:_DEPLOY_NAME_MAX]

    agent_key = req.agent_key or _agent_key_from_slug(slug)
    from app.services.runtime.registries.runtime_registry import is_valid_agent_key
    if not is_valid_agent_key(agent_key):
        raise BadRequestError(
            message=f"智能体标识 {agent_key} 不合法（2–64 字符，首尾为字母数字）",
            message_key="errors.deploy.invalid_agent_key",
        )
    if req.agent_key:
        # 调用方指名的 key 撞了就报错：静默改名等于把它要的那个 agent 换成了别的
        await assert_agent_key_free(host.id, agent_key, db)
    else:
        # slug 推导出来的只是默认值，撞了往后排。自建实例默认 attach 之后，用户
        # 建一个 slug 恰好等于某内置模板 slug 的实例就会撞上，不该因此建不了
        agent_key = await allocate_agent_key(host.id, agent_key, db)

    from app.models.org_llm_key import SystemLlmKey
    sys_prov_result = await db.execute(
        select(SystemLlmKey.provider).where(
            SystemLlmKey.is_active.is_(True),
            SystemLlmKey.deleted_at.is_(None),
        )
    )
    org_active_providers = [r[0] for r in sys_prov_result.all()]

    is_docker = host.compute_provider == "docker"
    api_url = settings.AGENT_API_BASE_URL
    tunnel_url = settings.TUNNEL_BASE_URL
    if is_docker:
        api_url = _rewrite_docker_callback_url(api_url)
        if tunnel_url:
            tunnel_url = _rewrite_docker_callback_url(tunnel_url)

    # 客居实例有**自己的**隧道令牌。共用宿主的令牌等于共用身份，隧道服务端按
    # instance_id 唯一化连接，同 id 的后来者会把前者踢掉（4010 replaced）。
    gateway_token = _secrets.token_hex(24)
    env_vars: dict[str, str] = {
        "GATEWAY_TOKEN": gateway_token,
        "OPENCLAW_GATEWAY_TOKEN": gateway_token,
        "STAFFOS_TOKEN": gateway_token,
        "STAFFOS_API_URL": api_url,
    }
    if tunnel_url:
        env_vars["STAFFOS_TUNNEL_URL"] = tunnel_url

    from app.services import project_service
    effective_project_id = await project_service.resolve_project_id(
        db, user, project_id,
    )

    instance = Instance(
        name=req.name,
        slug=slug,
        cluster_id=host.cluster_id,
        namespace=host.namespace,
        image_version=host.image_version,
        replicas=0,
        # 不占独立资源，配额与总览统计据此跳过客居实例
        cpu_request="0", cpu_limit="0", mem_request="0", mem_limit="0",
        storage_class=None, storage_size="0",
        service_type=host.service_type,
        ingress_domain=host.ingress_domain,
        compute_provider=host.compute_provider,
        proxy_token=gateway_token,
        **instance_gateway_token.issue_fields(),
        env_vars=_json.dumps(env_vars),
        llm_providers=_compute_llm_providers(req.llm_configs, org_active_providers),
        runtime=host.runtime,
        # 客居实例没有自己的容器与网络策略，环境在这里只是**归因记录**：
        # 它跑在宿主的规格与出口策略下。挂它是为了让会话答得出「跑在哪个环境上」。
        environment_id=req.environment_id,
        host_instance_id=host.id,
        agent_key=agent_key,
        status=InstanceStatus.deploying,
        created_by=user.id,
        project_id=effective_project_id,
    )
    db.add(instance)
    await db.commit()
    await db.refresh(instance)

    env_vars["STAFFOS_INSTANCE_ID"] = str(instance.id)
    instance.env_vars = _json.dumps(env_vars)
    await db.commit()

    from app.models.instance_member import InstanceMember, InstanceRole
    db.add(InstanceMember(
        instance_id=instance.id, user_id=user.id, role=InstanceRole.admin,
    ))
    await db.commit()

    await _persist_instance_provider_configs(db, instance.id, req.llm_configs)

    template_skill_slugs, template_spec = await _resolve_template_payload(db, req.template_id)

    record = await _create_deploy_record(db, instance.id, host.image_version, user.id)

    return record.id, _DeployContext(
        record_id=record.id,
        instance_id=instance.id,
        cluster_id=host.cluster_id,
        name=slug,
        namespace=host.namespace,
        image_version=host.image_version,
        replicas=0,
        cpu_request="0", cpu_limit="0", mem_request="0", mem_limit="0",
        storage_class=None, storage_size="0",
        quota_cpu=req.quota_cpu, quota_mem=req.quota_mem,
        env_vars=env_vars,
        advanced_config=None,
        org_id=None,
        has_llm_configs=bool(req.llm_configs),
        # 供应商密钥是容器级的（.qwenpaw/.secret/providers），由宿主统一维护，
        # 客居实例写一遍只会把邻居的配置覆盖掉
        should_sync_runtime_llm_config=False,
        template_id=req.template_id,
        template_skill_slugs=template_skill_slugs,
        template_spec=template_spec,
        compute_provider=host.compute_provider,
        runtime=host.runtime,
        host_instance_id=host.id,
        agent_key=agent_key,
        agent_name=req.name,
        agent_description=(req.advanced_config or {}).get("description", "") if req.advanced_config else "",
        tunnel_token=gateway_token,
        api_url=api_url,
        tunnel_url=tunnel_url or "",
    )


def _apply_runtime_default_env(ctx: _DeployContext) -> None:
    """把引擎声明的默认环境变量补进 ctx.env_vars（已有的键不覆盖）。

    只改 ctx，不落 instance.env_vars：这样引擎默认值是声明式的，改了 RuntimeSpec
    下次部署或重建就生效，不用给存量实例写数据迁移；实例里显式配过的值也仍然赢。
    """
    from app.services.runtime.registries.runtime_registry import spec_of

    default_env = spec_of(ctx.runtime).default_env
    if not default_env:
        return
    env_vars = dict(ctx.env_vars or {})
    for key, value in default_env:
        env_vars.setdefault(key, value)
    ctx.env_vars = env_vars


async def execute_deploy_pipeline(ctx: _DeployContext) -> None:
    """
    后台异步阶段：根据 compute_provider 选择部署方式。
    K8s 走完整的内置管道；Docker/Process 等委托给 ComputeProvider。
    """
    _apply_runtime_default_env(ctx)
    # 预查 tags 含 "builtin" 的内置技能 slug 列表（K8s / Docker 两条路径共用）
    from app.services.skill_service import get_builtin_skill_slugs
    ctx.builtin_skill_slugs = await get_builtin_skill_slugs(
        exclude_slugs=set(ctx.template_skill_slugs or [])
    )

    if ctx.host_instance_id:
        # 客居实例没有容器要建，容器编排相关的分支一条都不走
        try:
            await _execute_via_attach(ctx)
        finally:
            _unregister_deploy_task(ctx.record_id)
        return

    if ctx.compute_provider != "k8s":
        try:
            await _execute_via_compute_provider(ctx)
        finally:
            _unregister_deploy_task(ctx.record_id)
        return

    from app.core.deps import async_session_factory
    from app.services.config_service import get_config

    steps = list(DEPLOY_STEPS_BASE)
    if ctx.should_sync_runtime_llm_config:
        steps.append("应用实例配置")
    if ctx.template_skill_slugs or ctx.builtin_skill_slugs:
        steps.append("安装技能")
    if ctx.template_spec:
        steps.append(TEMPLATE_APPLY_STEP)
    total = len(steps)

    try:
        await _execute_deploy_inner(ctx, async_session_factory, get_config, total, steps)
    finally:
        _unregister_deploy_task(ctx.record_id)


TEMPLATE_APPLY_STEP = "应用模板配置"


async def _apply_template_spec(
    ctx: _DeployContext, instance: Instance, db: AsyncSession,
) -> str:
    """下发模板的人设/MCP/知识库，返回附在部署成功提示后的警告文案（无降级则空串）。

    必须排在技能安装与 ``restart_instance`` **之后**：引擎初始化会把自带的默认
    AGENTS.md / SOUL.md / PROFILE.md 拷进工作区，提前写会被冲掉。

    失败不回滚实例 —— 与 LLM 配置同步、技能安装同样的处置：实例已经跑起来了，
    人设没写进去用户可以在智能体设置里手改，没必要把整个部署判失败。
    """
    if not ctx.template_spec:
        return ""
    from app.services.agent_template_service import apply_spec_to_instance

    try:
        result = await apply_spec_to_instance(instance, ctx.template_spec, db)
    except Exception as e:
        logger.warning(
            "模板配置应用失败（非致命） [deploy_id=%s, instance_id=%s]: %s",
            ctx.record_id, ctx.instance_id, e, exc_info=True,
        )
        return "（模板配置应用失败，可在智能体设置里手动补齐）"

    degraded = result.get("degraded") or []
    if degraded:
        return f"（模板有 {len(degraded)} 项降级，详见智能体详情）"
    return ""


DOCKER_DEPLOY_STEPS = ["环境预检查", "启动容器", "等待容器就绪", "部署完成"]


async def _execute_via_compute_provider(ctx: _DeployContext) -> None:
    """非 K8s 环境：通过 COMPUTE_REGISTRY 查找对应 provider 并委托部署。"""
    from app.core.deps import async_session_factory
    from app.services.runtime.compute.base import InstanceComputeConfig
    from app.services.runtime.registries.compute_registry import COMPUTE_REGISTRY
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY

    spec = COMPUTE_REGISTRY.get(ctx.compute_provider)
    if spec is None or spec.provider is None:
        logger.error("未注册的 compute_provider: %s", ctx.compute_provider)
        await _mark_deploy_failed(ctx, f"未注册的 compute_provider: {ctx.compute_provider}")
        return

    provider = spec.provider
    total = len(DOCKER_DEPLOY_STEPS)
    step_names = list(DOCKER_DEPLOY_STEPS)

    env_vars = dict(ctx.env_vars or {})
    if "DOCKER_IMAGE" not in env_vars:
        async with async_session_factory() as db:
            from app.services.registry_service import resolve_image_registry
            image_registry = await resolve_image_registry(db, ctx.runtime) or ctx.runtime or "openclaw"
            env_vars["DOCKER_IMAGE"] = f"{image_registry}:{ctx.image_version}"

    rt_spec = RUNTIME_REGISTRY.get(ctx.runtime)
    gw_port = rt_spec.gateway_port if rt_spec else 18789

    config = InstanceComputeConfig(
        instance_id=ctx.instance_id,
        name=ctx.name,
        slug=ctx.name,
        namespace=ctx.namespace,
        image_version=ctx.image_version,
        runtime=ctx.runtime,
        gateway_port=gw_port,
        replicas=ctx.replicas,
        cpu_request=ctx.cpu_request,
        cpu_limit=ctx.cpu_limit,
        mem_request=ctx.mem_request,
        mem_limit=ctx.mem_limit,
        storage_class=ctx.storage_class,
        storage_size=ctx.storage_size,
        env_vars=env_vars,
        advanced_config=ctx.advanced_config or {},
        force_pull=ctx.force_pull,
    )

    event_bus.publish(
        "deploy_progress",
        DeployProgress(
            deploy_id=ctx.record_id, step=1, total_steps=total,
            current_step=step_names[0], status="in_progress",
            message=None, percent=10,
            step_names=step_names,
        ).model_dump(),
    )

    event_bus.publish(
        "deploy_progress",
        DeployProgress(
            deploy_id=ctx.record_id, step=2, total_steps=total,
            current_step=step_names[1], status="in_progress",
            message=None, percent=30,
        ).model_dump(),
    )

    try:
        result = await provider.create_instance(config)
        logger.info("ComputeProvider[%s] 部署完成: %s", ctx.compute_provider, result)
    except Exception as e:
        logger.exception("ComputeProvider[%s] 部署失败", ctx.compute_provider)
        await _mark_deploy_failed(ctx, str(e)[:500])
        event_bus.publish(
            "deploy_progress",
            DeployProgress(
                deploy_id=ctx.record_id, step=total, total_steps=total,
                current_step="失败", status="failed",
                message=str(e)[:200], percent=100,
            ).model_dump(),
        )
        return

    # ── 等待容器就绪（对齐 K8s Step 9 的 readiness 门控） ──
    probe_path = rt_spec.health_probe_path if rt_spec else "/healthz"
    ready_timeout_s = rt_spec.docker_ready_timeout_s if rt_spec else 60
    container_ready = False

    event_bus.publish(
        "deploy_progress",
        DeployProgress(
            deploy_id=ctx.record_id, step=3, total_steps=total,
            current_step=step_names[2], status="in_progress",
            message=None, percent=50,
        ).model_dump(),
    )

    if probe_path and result.endpoint:
        from app.services.runtime.compute.base import http_probe

        ticks = max(1, ready_timeout_s // 2)
        for tick in range(ticks):  # ticks x 2s = ready_timeout_s
            probe_result = await http_probe(result.endpoint, path=probe_path)
            if probe_result.get("healthy"):
                container_ready = True
                break
            pct = 50 + min(tick, 15)  # 50 → 65, 不超过 65
            event_bus.publish(
                "deploy_progress",
                DeployProgress(
                    deploy_id=ctx.record_id, step=3, total_steps=total,
                    current_step=step_names[2], status="in_progress",
                    message=f"等待容器健康检查通过... ({(tick + 1) * 2}s/60s)",
                    percent=pct,
                ).model_dump(),
            )
            await asyncio.sleep(2)
    else:
        await asyncio.sleep(5)
        container_ready = True

    if not container_ready:
        timeout_msg = f"容器健康检查超时（{ready_timeout_s}s）"
        logger.error("Docker 部署超时: instance=%s endpoint=%s path=%s", ctx.name, result.endpoint, probe_path)
        # 只有首次部署才清容器：那是这条管道自己刚建出来的。重建 / 升级超时时容器
        # 归用户所有，多半只是起得比探测窗口慢，销毁掉既断了自愈的机会，也让人没法
        # 进去看日志。
        if ctx.action in _DISPOSABLE_ON_FAILURE:
            try:
                await provider.destroy_instance(result)
            except Exception:
                logger.warning("健康检查超时后清理容器失败", exc_info=True)
        await _mark_deploy_failed(ctx, timeout_msg)
        event_bus.publish(
            "deploy_progress",
            DeployProgress(
                deploy_id=ctx.record_id, step=total, total_steps=total,
                current_step="失败", status="failed",
                message=timeout_msg, percent=100,
            ).model_dump(),
        )
        return

    async with async_session_factory() as db:
        rec_result = await db.execute(
            select(DeployRecord).where(
                DeployRecord.id == ctx.record_id,
                DeployRecord.deleted_at.is_(None),
            )
        )
        record = rec_result.scalar_one()
        record.status = DeployStatus.success
        record.finished_at = datetime.now(timezone.utc)

        inst_result = await db.execute(
            select(Instance).where(
                Instance.id == ctx.instance_id,
                Instance.deleted_at.is_(None),
            )
        )
        instance = inst_result.scalar_one()
        instance.status = InstanceStatus.running

        if hasattr(result, "extra") and result.extra.get("compose_path"):
            adv = _json.loads(instance.advanced_config) if instance.advanced_config else {}
            adv["compose_path"] = result.extra["compose_path"]
            instance.advanced_config = _json.dumps(adv)

        await db.commit()

        adapter = _post_deploy_adapter(ctx.runtime)
        if adapter is not None:
            from app.services.llm_config_service import sync_runtime_llm_config
            try:
                await adapter.ensure_post_deploy_config(instance, db)
                if ctx.should_sync_runtime_llm_config:
                    await sync_runtime_llm_config(instance, db)
            except Exception as e:
                logger.warning(
                    "Docker 部署后注入配置失败（非致命） [deploy_id=%s, instance_id=%s]: %s",
                    ctx.record_id,
                    ctx.instance_id,
                    e,
                    exc_info=True,
                )

        # ── Docker 实例技能自动安装（模板技能 + builtin 技能） ──
        template_skill_slugs = list(ctx.template_skill_slugs or [])
        builtin_skill_slugs = list(ctx.builtin_skill_slugs or [])
        skill_slugs_to_install = template_skill_slugs + builtin_skill_slugs
        if skill_slugs_to_install:
            from app.services.skill_service import install_skill_prerestart
            failed_skills: list[str] = []
            installed_any = False
            for skill_slug in skill_slugs_to_install:
                for attempt in range(3):
                    try:
                        await install_skill_prerestart(ctx.instance_id, skill_slug)
                        installed_any = True
                        break
                    except Exception as ge:
                        if attempt < 2:
                            logger.warning(
                                "Docker 技能安装失败（第 %d 次重试）: slug=%s err=%s",
                                attempt + 1, skill_slug, ge,
                            )
                            await asyncio.sleep(2)
                        else:
                            logger.warning(
                                "Docker 技能安装失败（已重试 2 次）: slug=%s err=%s",
                                skill_slug, ge,
                            )
                            failed_skills.append(skill_slug)
                await asyncio.sleep(1)
            if installed_any:
                try:
                    from app.services.instance_service import restart_instance
                    await restart_instance(ctx.instance_id, db)
                except Exception as restart_err:
                    logger.warning("Docker 技能安装后重启失败: %s", restart_err)
            if failed_skills:
                logger.warning(
                    "Docker 部署技能安装部分失败: %s", ", ".join(failed_skills),
                )

        # ── 应用模板配置（人设/MCP/知识库），必须排在技能安装与重启之后 ──
        await _apply_template_spec(ctx, instance, db)
        # 同步 MCP 配置到引擎配置文件
        try:
            from app.services.mcp_config_sync_service import sync_mcp_config
            await sync_mcp_config(ctx.instance_id, db)
        except Exception:
            logger.warning("Docker 部署后 MCP 配置同步失败: %s", ctx.instance_id, exc_info=True)
        if ctx.template_id:
            try:
                from app.services.instance_template_service import increment_use_count
                await increment_use_count(db, ctx.template_id)
            except Exception:
                logger.warning(
                    "Docker 部署模板使用计数更新失败: %s", ctx.template_id, exc_info=True,
                )

    event_bus.publish(
        "deploy_progress",
        DeployProgress(
            deploy_id=ctx.record_id, step=total, total_steps=total,
            current_step=step_names[-1], status="success",
            message="部署成功", percent=100,
        ).model_dump(),
    )


ATTACH_DEPLOY_STEPS = ["宿主预检查", "创建智能体", "安装技能", "启动智能体"]


def _publish_attach_progress(
    ctx: _DeployContext, step: int, percent: int,
    *, status: str = "in_progress", message: str | None = None,
) -> None:
    total = len(ATTACH_DEPLOY_STEPS)
    event_bus.publish(
        "deploy_progress",
        DeployProgress(
            deploy_id=ctx.record_id, step=step, total_steps=total,
            current_step=ATTACH_DEPLOY_STEPS[min(step, total) - 1],
            status=status, message=message, percent=percent,
            step_names=ATTACH_DEPLOY_STEPS if step == 1 else None,
        ).model_dump(),
    )


async def _execute_via_attach(ctx: _DeployContext) -> None:
    """attach 模式的后台阶段：在宿主容器里加一个 agent 并拉起来。

    顺序是刻意的 —— 建 agent → 写隧道身份 → 装技能 → 下发人设 → **最后**启用。
    QwenPaw 建 agent 时只是把工作区和配置铺好，并不启动它（能启动的只有
    ``PATCH /toggle``），所以把启用放在最后，agent 一起来就是完整状态，不必像独占
    部署那样装完技能再重启一次；而重启在共享宿主里代价是全容器的，其它客居实例会
    跟着断线。
    """
    from app.core.deps import async_session_factory
    from app.services.nfs_mount import remote_fs
    from app.services.runtime import qwenpaw_agent_api as agent_api

    _publish_attach_progress(ctx, 1, 10)

    async with async_session_factory() as db:
        inst_result = await db.execute(
            select(Instance).where(
                Instance.id == ctx.instance_id, Instance.deleted_at.is_(None),
            )
        )
        instance = inst_result.scalar_one_or_none()
        if instance is None:
            logger.warning("attach 部署：实例已不存在 %s", ctx.instance_id)
            return

        port = agent_api.gateway_port_for(ctx.runtime)
        agent_created = False

        _publish_attach_progress(ctx, 2, 30)
        try:
            # remote_fs 会解析到宿主容器；路径里的 agent_key 保证读写落在
            # 本实例自己的工作区，不串到邻居头上
            async with remote_fs(instance, db) as fs:
                existing = await agent_api.list_agent_ids(fs, port=port)
                if ctx.agent_key in existing:
                    # 重试 / 自愈路径：agent 已在，复用它，只把配置重写一遍
                    logger.info("attach 部署：宿主中已存在 agent %s，复用", ctx.agent_key)
                else:
                    await agent_api.create_agent(
                        fs, ctx.agent_key, ctx.agent_name or instance.name,
                        ctx.agent_description, port=port,
                    )
                    agent_created = True

                await agent_api.write_tunnel_channel(
                    fs, ctx.agent_key,
                    instance_id=str(instance.id),
                    token=ctx.tunnel_token,
                    api_url=ctx.api_url,
                    tunnel_url=ctx.tunnel_url,
                )
        except Exception as e:
            logger.exception("attach 部署失败: instance=%s", ctx.instance_id)
            if agent_created:
                await _rollback_attached_agent(instance, db, ctx.agent_key, port)
            await _mark_deploy_failed(ctx, str(e)[:500])
            _publish_attach_progress(
                ctx, len(ATTACH_DEPLOY_STEPS), 100,
                status="failed", message=str(e)[:200],
            )
            return

        # ── 技能安装（模板技能 + builtin 技能）──
        _publish_attach_progress(ctx, 3, 55)
        skill_slugs = list(ctx.template_skill_slugs or []) + list(ctx.builtin_skill_slugs or [])
        failed_skills: list[str] = []
        if skill_slugs:
            from app.services.skill_service import install_skill_prerestart
            for skill_slug in skill_slugs:
                try:
                    await install_skill_prerestart(ctx.instance_id, skill_slug)
                except Exception as ge:
                    logger.warning("attach 技能安装失败: slug=%s err=%s", skill_slug, ge)
                    failed_skills.append(skill_slug)
        if failed_skills:
            logger.warning("attach 部署技能安装部分失败: %s", ", ".join(failed_skills))

        # ── 人设 / MCP / 知识库（必须在技能之后、启用之前）──
        await _apply_template_spec(ctx, instance, db)

        # ── 启用 agent：到这一步 agent 才真正跑起来并连上隧道 ──
        _publish_attach_progress(ctx, 4, 80)
        try:
            async with remote_fs(instance, db) as fs:
                await agent_api.set_agent_enabled(fs, ctx.agent_key, True, port=port)
        except Exception as e:
            logger.exception("attach 部署：启用 agent 失败 instance=%s", ctx.instance_id)
            if agent_created:
                await _rollback_attached_agent(instance, db, ctx.agent_key, port)
            await _mark_deploy_failed(ctx, str(e)[:500])
            _publish_attach_progress(
                ctx, len(ATTACH_DEPLOY_STEPS), 100,
                status="failed", message=str(e)[:200],
            )
            return

        # ── 启用后重写隧道配置 ──────────────────────────────────
        # toggle 启动 agent 时引擎可能重新初始化工作区并覆盖 agent.json，
        # 导致此前 write_tunnel_channel 写入的 staffos 隧道身份丢失。
        # 在 toggle 之后重新写入，AgentConfigWatcher（per-agent 文件监听）
        # 会检测到 agent.json 变化并自动让桥接进程重读配置，用正确的
        # instance_id / token 连接隧道。reload_agent 是额外的即时重载提示，
        # 失败不影响文件监听的自然生效。
        try:
            async with remote_fs(instance, db) as fs:
                await agent_api.write_tunnel_channel(
                    fs, ctx.agent_key,
                    instance_id=str(instance.id),
                    token=ctx.tunnel_token,
                    api_url=ctx.api_url,
                    tunnel_url=ctx.tunnel_url,
                )
        except Exception as e:
            logger.warning(
                "attach 部署：启用后重写隧道配置失败 instance=%s: %s",
                ctx.instance_id, e,
            )
        try:
            async with remote_fs(instance, db) as fs:
                await agent_api.reload_agent(fs, ctx.agent_key, port=port)
        except Exception as e:
            logger.debug(
                "attach 部署：reload_agent 非关键失败 instance=%s: %s",
                ctx.instance_id, e,
            )

        rec_result = await db.execute(
            select(DeployRecord).where(
                DeployRecord.id == ctx.record_id, DeployRecord.deleted_at.is_(None),
            )
        )
        record = rec_result.scalar_one()
        record.status = DeployStatus.success
        record.finished_at = datetime.now(timezone.utc)
        instance.status = InstanceStatus.running
        instance.available_replicas = 1
        await db.commit()

        try:
            from app.services.mcp_config_sync_service import sync_mcp_config
            await sync_mcp_config(ctx.instance_id, db)
        except Exception:
            logger.warning("attach 部署后 MCP 配置同步失败: %s", ctx.instance_id, exc_info=True)

        if ctx.template_id:
            try:
                from app.services.instance_template_service import increment_use_count
                await increment_use_count(db, ctx.template_id)
            except Exception:
                logger.warning(
                    "attach 部署模板使用计数更新失败: %s", ctx.template_id, exc_info=True,
                )

    _publish_attach_progress(
        ctx, len(ATTACH_DEPLOY_STEPS), 100, status="success", message="部署成功",
    )


async def _rollback_attached_agent(
    instance: Instance, db: AsyncSession, agent_key: str, port: int,
) -> None:
    """attach 失败时把刚建的 agent 从宿主里摘掉，别留个半成品占着名字。"""
    from app.services.nfs_mount import remote_fs
    from app.services.runtime import qwenpaw_agent_api as agent_api

    try:
        async with remote_fs(instance, db) as fs:
            await agent_api.delete_agent(fs, agent_key, port=port)
    except Exception:
        logger.warning(
            "attach 回滚：删除宿主 agent %s 失败，需人工清理", agent_key, exc_info=True,
        )


# 失败即清掉实例的动作：只有「从无到有」的那几种。重建 / 升级 / 回滚 / 恢复动的
# 都是已经在用的实例，失败了也只能标状态——软删会让智能体连同它的历史一起从列表里
# 消失，而容器数据其实还在盘上。
_DISPOSABLE_ON_FAILURE = {DeployAction.deploy, DeployAction.create}


async def _mark_deploy_failed(ctx: _DeployContext, message: str) -> None:
    """标记部署记录为失败。

    首次部署失败会连带软删实例——建到一半的实例留在列表里没有意义。重建 / 引擎
    升级失败只把实例置为 ``failed``：实例是用户已经在用的，数据目录还在，用户要能
    看到它并重试。
    """
    from app.core.deps import async_session_factory

    disposable = ctx.action in _DISPOSABLE_ON_FAILURE
    try:
        async with async_session_factory() as db:
            rec_result = await db.execute(
                select(DeployRecord).where(
                    DeployRecord.id == ctx.record_id,
                    DeployRecord.deleted_at.is_(None),
                )
            )
            record = rec_result.scalar_one()
            record.status = DeployStatus.failed
            record.message = message
            record.finished_at = datetime.now(timezone.utc)

            inst_result = await db.execute(
                select(Instance).where(
                    Instance.id == ctx.instance_id,
                    Instance.deleted_at.is_(None),
                )
            )
            instance = inst_result.scalar_one()
            if disposable:
                instance.soft_delete()
                await db.execute(
                    update(DeployRecord)
                    .where(DeployRecord.instance_id == ctx.instance_id, DeployRecord.deleted_at.is_(None))
                    .values(deleted_at=func.now())
                )
            else:
                instance.status = InstanceStatus.failed
            await db.commit()
    except Exception:
        logger.exception("标记部署失败状态时出错")


async def _execute_deploy_inner(ctx, async_session_factory, get_config, total, steps) -> None:
    """实际的部署管道逻辑（拆出来方便 finally 注销任务）。"""

    first_event = True

    def _publish(
        step: int, step_name: str, status: str = "in_progress",
        message: str | None = None, logs: list[str] | None = None,
    ):
        nonlocal first_event
        if status in ("success", "failed"):
            pct = round(step / total * 100, 1)
        else:
            pct = round((step - 0.5) / total * 100, 1)
        event_bus.publish(
            "deploy_progress",
            DeployProgress(
                deploy_id=ctx.record_id,
                step=step,
                total_steps=total,
                current_step=step_name,
                status=status,
                message=message,
                percent=pct,
                logs=logs,
                step_names=steps if first_event else None,
            ).model_dump(),
        )
        first_event = False

    await asyncio.sleep(0.3)

    async with async_session_factory() as db:
        try:
            # Step 1: 预检（同步阶段已完成，标记通过）
            _publish(1, steps[0])

            cluster_result = await db.execute(
                select(Cluster).where(
                    Cluster.id == ctx.cluster_id,
                    Cluster.deleted_at.is_(None),
                )
            )
            cluster = cluster_result.scalar_one()
            from app.services.runtime.registries.compute_registry import require_k8s_client
            k8s = await require_k8s_client(cluster)

            labels = build_labels(ctx.name, ctx.instance_id, ctx.image_version)

            # Step 2: 创建命名空间 + ResourceQuota
            _publish(2, steps[1])
            adapter = get_deploy_adapter()
            ns_labels = adapter.get_namespace_labels(ctx.org_id)
            await k8s.ensure_namespace(ctx.namespace, extra_labels=ns_labels)
            rq = build_resource_quota(
                f"{ctx.namespace}-quota", ctx.namespace,
                cpu=ctx.quota_cpu, mem=ctx.quota_mem,
                storage=ctx.storage_size,
            )
            await k8s.create_or_skip(k8s.core.create_namespaced_resource_quota, ctx.namespace, rq)

            # Step 3: 创建 ConfigMap
            _publish(3, steps[2])
            if ctx.env_vars:
                cm = build_configmap(f"{ctx.name}-config", ctx.namespace, ctx.env_vars, labels)
                await k8s.create_or_skip(k8s.core.create_namespaced_config_map, ctx.namespace, cm)

            # Step 4: 创建 PVC（使用实例指定的 StorageClass）
            _publish(4, steps[3])
            pvc_name = f"{ctx.name}-root-data"
            logger.info("使用 StorageClass: %s, 存储大小: %s", ctx.storage_class, ctx.storage_size)
            access_modes = [ctx.pvc_access_mode] if ctx.pvc_access_mode else None
            pvc = build_pvc(pvc_name, ctx.namespace, ctx.storage_size, ctx.storage_class, labels, access_modes=access_modes)
            await k8s.create_or_skip(k8s.core.create_namespaced_persistent_volume_claim, ctx.namespace, pvc)

            # Step 5: 创建 Deployment（含镜像拉取凭据）
            _publish(5, steps[4])
            from app.services.registry_service import resolve_image_registry
            from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY as _RT_REG
            image_registry = await resolve_image_registry(db, ctx.runtime) or "openclaw"
            image = f"{image_registry}:{ctx.image_version}"
            _rt_spec = _RT_REG.get(ctx.runtime)
            gw_port = _rt_spec.gateway_port if _rt_spec else 18789

            # 创建镜像仓库拉取凭据 Secret（如果配置了仓库用户名密码）
            registry_username = await get_config("registry_username", db)
            registry_password = await get_config("registry_password", db)
            pull_secret_name: str | None = None
            if registry_username and registry_password and image_registry:
                from app.services.k8s.resource_builder import REGISTRY_SECRET_NAME, build_registry_secret
                secret = build_registry_secret(
                    ctx.namespace, image_registry, registry_username, registry_password,
                )
                await k8s.create_or_skip(k8s.core.create_namespaced_secret, ctx.namespace, secret)
                pull_secret_name = REGISTRY_SECRET_NAME
                logger.info("已创建镜像拉取凭据 Secret: %s/%s", ctx.namespace, REGISTRY_SECRET_NAME)

            _liveness_path = _rt_spec.health_probe_path if _rt_spec else "/healthz"
            _readiness_path = _rt_spec.readiness_probe_path if _rt_spec else None
            _has_init = _rt_spec.has_init_script if _rt_spec else True
            dep = build_deployment(
                name=ctx.name,
                namespace=ctx.namespace,
                image=image,
                replicas=ctx.replicas,
                labels=labels,
                configmap_name=f"{ctx.name}-config" if ctx.env_vars else None,
                pvc_name=pvc_name,
                cpu_request=ctx.cpu_request,
                cpu_limit=ctx.cpu_limit,
                mem_request=ctx.mem_request,
                mem_limit=ctx.mem_limit,
                port=gw_port,
                env_vars=ctx.env_vars,
                advanced_config=ctx.advanced_config,
                image_pull_secret=pull_secret_name,
                health_probe_path=_liveness_path,
                readiness_probe_path=_readiness_path or _liveness_path,
                has_init_script=_has_init,
                needs_userns_sandbox=bool(
                    _rt_spec and _rt_spec.needs_userns_sandbox,
                ),
            )
            await k8s.apply(
                k8s.apps.create_namespaced_deployment,
                k8s.apps.patch_namespaced_deployment,
                ctx.namespace,
                ctx.name,
                dep,
            )

            # Step 6: 创建 Service（固定 ClusterIP）
            _publish(6, steps[5])
            svc = build_service(ctx.name, ctx.namespace, labels, port=gw_port)
            await k8s.create_or_skip(k8s.core.create_namespaced_service, ctx.namespace, svc)

            # Step 7: 创建 Ingress（自动子域名路由）
            _publish(7, steps[6])
            ingress_base_domain = await get_config("ingress_base_domain", db)
            subdomain_suffix = await get_config("ingress_subdomain_suffix", db)
            tls_secret_name = await get_config("tls_secret_name", db)
            if ingress_base_domain:
                if subdomain_suffix:
                    ingress_host = f"{ctx.name}-{subdomain_suffix}.{ingress_base_domain}"
                else:
                    ingress_host = f"{ctx.name}.{ingress_base_domain}"
                inst_tls = adapter.get_tls_secret(tls_secret_name, bool(ctx.proxy_endpoint))
                ing = build_ingress(
                    ctx.name, ctx.namespace, ingress_host, labels,
                    port=gw_port,
                    tls_secret_name=inst_tls,
                    ingress_class=cluster.ingress_class,
                )
                await k8s.create_or_skip(k8s.networking.create_namespaced_ingress, ctx.namespace, ing)
                inst_result = await db.execute(
                    select(Instance).where(
                        Instance.id == ctx.instance_id,
                        Instance.deleted_at.is_(None),
                    )
                )
                instance = inst_result.scalar_one()
                instance.ingress_domain = ingress_host
                await db.commit()
                await adapter.setup_proxy(ctx, ingress_host)
            else:
                logger.error("ingress_base_domain 未配置但部署已进入异步管道（前置校验应已拦截）")

            # Step 8: 配置网络策略（多租户隔离）
            _publish(8, steps[7])
            np_ingress_enabled = (await get_config("network_policy_ingress_enabled", db) or "true") != "false"
            np_egress_enabled = (await get_config("network_policy_egress_enabled", db) or "true") != "false"

            if not np_ingress_enabled and not np_egress_enabled:
                logger.info("NetworkPolicy disabled (both ingress & egress off), skipping for %s", ctx.namespace)
            else:
                peer_namespaces = []
                if ctx.advanced_config and ctx.advanced_config.get("network", {}).get("peers"):
                    peer_ids = ctx.advanced_config["network"]["peers"]
                    for pid in peer_ids:
                        peer_result = await db.execute(
                            select(Instance).where(Instance.id == pid, Instance.deleted_at.is_(None))
                        )
                        peer_inst = peer_result.scalar_one_or_none()
                        if peer_inst:
                            peer_namespaces.append(peer_inst.namespace)

                policy = await _resolve_network_policy_settings(ctx, db)
                deny_cidrs = policy["deny_cidrs"]
                allow_ports = policy["allow_ports"]
                ingress_cidrs = policy["ingress_cidrs"]
                egress_allow_cidrs = policy["egress_allow_cidrs"]

                np = build_network_policy(
                    f"{ctx.name}-isolation", ctx.namespace, labels,
                    peer_namespaces,
                    org_id=adapter.get_network_policy_org_id(ctx.org_id),
                    egress_deny_cidrs=deny_cidrs,
                    egress_allow_ports=allow_ports,
                    egress_allow_cidrs=egress_allow_cidrs,
                    platform_namespace=settings.PLATFORM_NAMESPACE,
                    ingress_enabled=np_ingress_enabled,
                    egress_enabled=np_egress_enabled,
                    ingress_allow_cidrs=ingress_cidrs,
                    platform_host_endpoints=_collect_platform_host_endpoints(),
                )
                try:
                    await k8s.networking.create_namespaced_network_policy(ctx.namespace, np)
                except Exception:
                    await k8s.networking.patch_namespaced_network_policy(
                        f"{ctx.name}-isolation", ctx.namespace, np
                    )

            # Step 9: 等待 Deployment 就绪（最多 300 秒）
            _publish(9, steps[8], logs=["开始等待 Pod 就绪..."])
            dep_status: dict = {"ready_replicas": 0, "available_replicas": 0}
            deployment_ready = False
            label_selector = f"app.kubernetes.io/name={ctx.name}"

            for tick in range(150):  # 150 x 2s = 300s
                dep_status = await k8s.get_deployment_status(ctx.namespace, ctx.name)
                if dep_status["ready_replicas"] >= ctx.replicas:
                    deployment_ready = True
                    break

                # 每 4 秒（2 个 tick）推送一次 Pod 诊断日志
                if tick % 2 == 1:
                    diag_lines: list[str] = []

                    # ── Pod 状态 ──
                    try:
                        pods = await k8s.list_pods(ctx.namespace, label_selector)
                        if not pods:
                            diag_lines.append("尚未发现 Pod（调度中）")
                        for pod in pods:
                            phase = pod.get("phase", "Unknown")
                            node = pod.get("node") or "未分配"
                            pod_short = pod.get("name", "?").split("-")[-1]
                            parts = [f"Pod ...{pod_short}: {phase} (节点: {node})"]
                            for c in pod.get("containers", []):
                                c_state = c.get("state", "unknown")
                                parts.append(f"{c['name']}={c_state}, restarts={c.get('restart_count', 0)}")
                            diag_lines.append(" | ".join(parts))
                    except Exception:
                        diag_lines.append("无法获取 Pod 状态")

                    # ── PVC 状态 ──
                    try:
                        pvcs = await k8s.core.list_namespaced_persistent_volume_claim(ctx.namespace)
                        for pvc in pvcs.items:
                            pvc_phase = pvc.status.phase if pvc.status else "Unknown"
                            sc = pvc.spec.storage_class_name or "(默认)"
                            diag_lines.append(f"PVC {pvc.metadata.name}: {pvc_phase} (StorageClass: {sc})")
                    except Exception:
                        logger.warning("Failed to list PVCs for deploy diag in %s", ctx.namespace, exc_info=True)

                    # ── K8s Events（最近 5 条） ──
                    try:
                        events = await k8s.core.list_namespaced_event(ctx.namespace)
                        recent = sorted(events.items, key=lambda e: e.last_timestamp or e.metadata.creation_timestamp or "", reverse=True)[:5]
                        for ev in recent:
                            diag_lines.append(f"Event: {ev.reason} — {(ev.message or '')[:200]}")
                    except Exception:
                        logger.warning("Failed to list Events for deploy diag in %s", ctx.namespace, exc_info=True)

                    # ── Deployment conditions ──
                    for cond in dep_status.get("conditions", []):
                        diag_lines.append(f"{cond['type']}: {cond.get('message', '')[:100]}")

                    elapsed = (tick + 1) * 2
                    diag_lines.append(f"已等待 {elapsed}s / 300s")
                    # 同时写入后端日志文件，方便事后排查
                    logger.info("[%s] 等待就绪诊断:\n  %s", ctx.name, "\n  ".join(diag_lines))
                    _publish(9, steps[8], logs=diag_lines)

                await asyncio.sleep(2)

            rec_result = await db.execute(
                select(DeployRecord).where(
                    DeployRecord.id == ctx.record_id,
                    DeployRecord.deleted_at.is_(None),
                )
            )
            record = rec_result.scalar_one()
            inst_result = await db.execute(
                select(Instance).where(
                    Instance.id == ctx.instance_id,
                    Instance.deleted_at.is_(None),
                )
            )
            instance = inst_result.scalar_one()

            if deployment_ready:
                record.status = DeployStatus.success
                record.finished_at = datetime.now(timezone.utc)
                instance.status = InstanceStatus.running
                instance.available_replicas = dep_status.get("available_replicas", 0)
                await db.commit()

                llm_sync_warning = ""
                # 硬编码引擎清单等于接第五个引擎时还得回来加一项（P2-E-3）
                post_deploy = _post_deploy_adapter(ctx.runtime)
                if post_deploy is not None:
                    from app.services.llm_config_service import sync_runtime_llm_config

                    try:
                        if ctx.should_sync_runtime_llm_config:
                            config_step = len(DEPLOY_STEPS_BASE) + 1
                            _publish(config_step, "应用实例配置")
                            await post_deploy.ensure_post_deploy_config(instance, db)
                            await sync_runtime_llm_config(instance, db)
                            _publish(config_step, "应用实例配置", status="success")
                        else:
                            await post_deploy.ensure_post_deploy_config(instance, db)
                    except Exception as e:
                        logger.warning(
                            "LLM 配置同步失败（非致命） [deploy_id=%s, instance_id=%s]: %s",
                            ctx.record_id, ctx.instance_id, e, exc_info=True,
                        )
                        llm_sync_warning = "（LLM 配置同步失败，可在管理后台手动重试）"
                        if ctx.should_sync_runtime_llm_config:
                            _publish(config_step, "应用实例配置", status="failed",
                                     message=str(e)[:200])

                skill_install_warning = ""
                # 合并模板技能与 tags 含 "builtin" 的内置技能一起安装，去重保序：
                # - 模板技能优先（保留模板用户期望的安装顺序）
                # - 内置技能追加在后（自动下发，免除用户手动安装内置技能）
                # builtin_skill_slugs 已在 outer pipeline 预查并透传到 ctx，这里直接复用
                template_skill_slugs = list(ctx.template_skill_slugs or [])
                builtin_skill_slugs = list(ctx.builtin_skill_slugs or [])
                skill_slugs_to_install: list[str] = template_skill_slugs + builtin_skill_slugs
                total_skill_count = len(skill_slugs_to_install)

                if skill_slugs_to_install:
                    from app.services.skill_service import install_skill_prerestart
                    # 按名定位而非 len(steps)：后面还可能追加「应用模板配置」步
                    skill_step = steps.index("安装技能") + 1
                    if template_skill_slugs and builtin_skill_slugs:
                        step_label = "安装模板与内置技能"
                    elif template_skill_slugs:
                        step_label = "安装模板技能"
                    else:
                        step_label = "安装内置技能"
                    _publish(skill_step, step_label)
                    failed_skills: list[str] = []
                    installed_any = False
                    max_retries = 2
                    for idx, skill_slug in enumerate(skill_slugs_to_install):
                        installed = False
                        for attempt in range(max_retries + 1):
                            try:
                                await install_skill_prerestart(ctx.instance_id, skill_slug)
                                installed = True
                                break
                            except Exception as ge:
                                if attempt < max_retries:
                                    logger.warning(
                                        "技能安装失败（第 %d 次重试）: slug=%s err=%s",
                                        attempt + 1, skill_slug, ge,
                                    )
                                    await asyncio.sleep(2)
                                else:
                                    logger.warning(
                                        "技能安装失败（已重试 %d 次）: slug=%s err=%s",
                                        max_retries, skill_slug, ge,
                                    )
                                    failed_skills.append(skill_slug)
                        if installed:
                            installed_any = True
                            if idx < total_skill_count - 1:
                                await asyncio.sleep(1)

                    if installed_any:
                        try:
                            from app.services.instance_service import restart_instance
                            await restart_instance(ctx.instance_id, db)
                        except Exception as restart_err:
                            logger.warning("技能安装后重启失败: %s", restart_err)

                    if failed_skills:
                        skill_install_warning = f"（{len(failed_skills)} 个技能安装失败: {', '.join(failed_skills)}）"
                        _publish(skill_step, step_label, status="success",
                                 message=f"{total_skill_count - len(failed_skills)}/{total_skill_count} 安装成功")
                    else:
                        _publish(skill_step, step_label, status="success")

                    if ctx.template_id:
                        try:
                            from app.services.instance_template_service import increment_use_count
                            await increment_use_count(db, ctx.template_id)
                        except Exception:
                            logger.warning("Failed to increment template use count for %s", ctx.template_id, exc_info=True)

                template_warning = ""
                if ctx.template_spec:
                    template_step = steps.index(TEMPLATE_APPLY_STEP) + 1
                    _publish(template_step, TEMPLATE_APPLY_STEP)
                    template_warning = await _apply_template_spec(ctx, instance, db)
                    _publish(template_step, TEMPLATE_APPLY_STEP, status="success",
                             message=template_warning or None)
                    # 同步 MCP 配置到引擎配置文件
                    try:
                        from app.services.mcp_config_sync_service import sync_mcp_config
                        await sync_mcp_config(ctx.instance_id, db)
                    except Exception:
                        logger.warning("K8s 部署后 MCP 配置同步失败: %s", ctx.instance_id, exc_info=True)

                success_msg = (
                    f"部署成功{llm_sync_warning}{skill_install_warning}{template_warning}"
                )
                _publish(total, "完成", status="success", message=success_msg)
                logger.info("部署成功: %s (namespace=%s)", ctx.name, ctx.namespace)
            else:
                # 超时未就绪 —— 标记失败，附带 Deployment 状态详情
                conditions = dep_status.get("conditions", [])
                cond_msg = "; ".join(
                    f"{c['type']}: {c.get('message', '')}" for c in conditions
                ) or "Deployment 未在 120 秒内就绪"

                # 清理 K8s namespace（级联删除所有资源）
                ns_cleaned = False
                try:
                    await k8s.core.delete_namespace(ctx.namespace)
                    ns_cleaned = True
                    logger.info("部署失败，已清理命名空间: %s", ctx.namespace)
                    _schedule_pv_cleanup(k8s, ctx.namespace)
                except Exception:
                    logger.warning("清理命名空间 %s 失败", ctx.namespace)

                await adapter.cleanup_proxy(ctx)

                record.status = DeployStatus.failed
                record.message = f"就绪超时: {cond_msg}"[:500]
                record.finished_at = datetime.now(timezone.utc)

                instance.soft_delete()
                await db.execute(
                    update(DeployRecord)
                    .where(DeployRecord.instance_id == ctx.instance_id, DeployRecord.deleted_at.is_(None))
                    .values(deleted_at=func.now())
                )
                await db.commit()

                cleanup_hint = "，命名空间已清理" if ns_cleaned else ""
                _publish(total, "失败", status="failed", message=f"Pod 未就绪: {cond_msg}{cleanup_hint}"[:200])
                logger.warning("部署超时未就绪: %s (namespace=%s) — %s", ctx.name, ctx.namespace, cond_msg)

        except asyncio.CancelledError:
            logger.info("部署协程被取消: %s", ctx.name)
            return

        except Exception as e:
            logger.exception("部署失败: %s", ctx.name)
            ns_cleaned = False
            try:
                cleanup_k8s = await require_k8s_client(cluster)
                await cleanup_k8s.core.delete_namespace(ctx.namespace)
                ns_cleaned = True
                logger.info("部署异常，已清理命名空间: %s", ctx.namespace)
                _schedule_pv_cleanup(cleanup_k8s, ctx.namespace)
            except Exception:
                logger.warning("清理命名空间 %s 失败", ctx.namespace)

            await adapter.cleanup_proxy(ctx)

            try:
                rec_result = await db.execute(
                    select(DeployRecord).where(
                        DeployRecord.id == ctx.record_id,
                        DeployRecord.deleted_at.is_(None),
                    )
                )
                record = rec_result.scalar_one()
                record.status = DeployStatus.failed
                record.message = str(e)[:500]
                record.finished_at = datetime.now(timezone.utc)

                inst_result = await db.execute(
                    select(Instance).where(
                        Instance.id == ctx.instance_id,
                        Instance.deleted_at.is_(None),
                    )
                )
                instance = inst_result.scalar_one()

                instance.soft_delete()
                await db.execute(
                    update(DeployRecord)
                    .where(DeployRecord.instance_id == ctx.instance_id, DeployRecord.deleted_at.is_(None))
                    .values(deleted_at=func.now())
                )
                await db.commit()
            except Exception:
                logger.exception("更新部署失败状态时出错")

            cleanup_hint = "，命名空间已清理" if ns_cleaned else ""
            _publish(total, "失败", status="failed", message=f"{str(e)[:180]}{cleanup_hint}")


async def reattach_instance(
    instance_id: str, host: Instance, user_id: str, db: AsyncSession,
) -> tuple[str, "_DeployContext"]:
    """把一个**已存在的**客居实例重新挂到 *host* 上（同步阶段）。

    用在宿主没了之后：``rebuild_instance`` 明确拒绝客居实例（重建是「毁掉容器再
    按 DB 建一遍」，客居没有自己的容器），但宿主换了一个之后，客居那行记录本身
    还是好的 —— 缺的只是「在新容器里再把这个 agent 建出来」。本函数就干这个：
    承载位置的字段照抄新宿主，业务身份（id、名字、人设、成员、会话）一概不动。

    保留原有的隧道令牌：实例 id 没变，令牌是它的身份而不是宿主的属性，换一个只
    会让历史记录对不上。令牌丢失（env_vars 被清空）时才现生成一个。

    返回 ``(deploy_id, ctx)``，调用方拿 ctx 去跑 :func:`execute_deploy_pipeline`。
    """
    instance = (await db.execute(
        select(Instance).where(
            Instance.id == instance_id, Instance.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if not instance:
        raise NotFoundError("实例不存在", message_key="errors.instance.not_found")

    from app.services.instance_carrier import assert_can_host
    await assert_can_host(host, db)

    env_vars = _json.loads(instance.env_vars) if instance.env_vars else {}
    gateway_token = (
        env_vars.get("GATEWAY_TOKEN")
        or env_vars.get("STAFFOS_TOKEN")
        or _secrets.token_hex(24)
    )

    is_docker = host.compute_provider == "docker"
    api_url = settings.AGENT_API_BASE_URL
    tunnel_url = settings.TUNNEL_BASE_URL
    if is_docker:
        api_url = _rewrite_docker_callback_url(api_url)
        if tunnel_url:
            tunnel_url = _rewrite_docker_callback_url(tunnel_url)

    env_vars.update({
        "GATEWAY_TOKEN": gateway_token,
        "OPENCLAW_GATEWAY_TOKEN": gateway_token,
        "STAFFOS_TOKEN": gateway_token,
        "STAFFOS_API_URL": api_url,
        "STAFFOS_INSTANCE_ID": str(instance.id),
    })
    if tunnel_url:
        env_vars["STAFFOS_TUNNEL_URL"] = tunnel_url

    # 承载位置照抄新宿主（容器定位要用），业务身份字段一个不碰
    instance.host_instance_id = host.id
    instance.cluster_id = host.cluster_id
    instance.namespace = host.namespace
    instance.image_version = host.image_version
    instance.compute_provider = host.compute_provider
    instance.runtime = host.runtime
    instance.service_type = host.service_type
    instance.ingress_domain = host.ingress_domain
    instance.env_vars = _json.dumps(env_vars)
    instance.proxy_token = gateway_token
    instance.status = InstanceStatus.deploying
    await db.commit()

    # 实例只记 template_slug（模板 id 会随模板重建变化），回查一次拿技能与人设：
    # 新容器里这个 agent 是从零建的，模板那份技能/人设得跟着重下一遍
    template_id = None
    if instance.template_slug:
        from app.models.instance_template import InstanceTemplate
        template_id = (await db.execute(
            select(InstanceTemplate.id).where(
                InstanceTemplate.slug == instance.template_slug,
                InstanceTemplate.deleted_at.is_(None),
            ).limit(1)
        )).scalars().first()

    template_skill_slugs, template_spec = await _resolve_template_payload(db, template_id)
    record = await _create_deploy_record(
        db, instance.id, host.image_version, user_id,
    )

    return record.id, _DeployContext(
        record_id=record.id,
        instance_id=instance.id,
        cluster_id=host.cluster_id,
        name=instance.slug or instance.name,
        namespace=host.namespace,
        image_version=host.image_version,
        replicas=0,
        cpu_request="0", cpu_limit="0", mem_request="0", mem_limit="0",
        storage_class=None, storage_size="0",
        quota_cpu="0", quota_mem="0",
        env_vars=env_vars,
        advanced_config=None,
        org_id=None,
        should_sync_runtime_llm_config=False,
        template_skill_slugs=template_skill_slugs,
        template_spec=template_spec,
        compute_provider=host.compute_provider,
        runtime=host.runtime,
        host_instance_id=host.id,
        agent_key=instance.agent_key or _agent_key_from_slug(instance.slug or ""),
        agent_name=instance.name,
        agent_description=instance.agent_description or "",
        tunnel_token=gateway_token,
        api_url=api_url,
        tunnel_url=tunnel_url or "",
    )


# ── Rebuild ────────────────────────────────────────────────

REBUILD_STEPS = [
    "检查实例状态",
    "重建命名空间",
    "重建 ConfigMap",
    "重建 PVC",
    "重建 Deployment",
    "重建 Service",
    "重建 Ingress",
    "配置网络策略",
    "等待 Deployment 就绪",
]


async def rebuild_instance(
    instance_id: str, user_id: str, db: AsyncSession, org_id: str | None = None,
    action: DeployAction = DeployAction.rebuild,
    force_pull: bool = False,
) -> tuple[str, "_DeployContext"]:
    """从 DB 状态重建 K8s 资源（同步阶段）。

    *action* 用于区分部署记录来源（重建 / 引擎版本升级），不影响执行逻辑。
    *force_pull* 让执行阶段强制重新拉取镜像，供「同 tag 但镜像内容变了」使用。
    """
    from app.core.exceptions import ConflictError

    result = await db.execute(
        select(Instance).where(Instance.id == instance_id, Instance.deleted_at.is_(None))
    )
    instance = result.scalar_one_or_none()
    if not instance:
        raise NotFoundError("实例不存在", message_key="errors.instance.not_found")

    transitional_statuses = {
        InstanceStatus.deploying, InstanceStatus.updating,
        InstanceStatus.rebuilding, InstanceStatus.restoring, InstanceStatus.deleting,
    }
    if instance.status in transitional_statuses:
        raise ConflictError(
            message=f"实例正在 {instance.status.value}，请等待完成后再操作",
            message_key="errors.instance.in_transitional_state",
        )

    from app.services.instance_carrier import is_guest, list_guests
    if is_guest(instance):
        # 重建是「毁掉容器再按 DB 建一遍」，客居实例根本没有自己的容器；真按
        # 宿主重建会把同容器里所有邻居的数据一起毁掉。
        raise ConflictError(
            message="该智能体与其他智能体共用容器，不支持重建",
            message_key="errors.instance.guest_rebuild_denied",
        )
    live_guests = await list_guests(instance.id, db)
    if live_guests:
        raise ConflictError(
            message=(
                f"该容器里还住着 {len(live_guests)} 个智能体，"
                "重建会一并销毁它们的数据，请先迁出"
            ),
            message_key="errors.instance.host_has_guests",
        )

    cluster_result = await db.execute(
        select(Cluster).where(Cluster.id == instance.cluster_id, Cluster.deleted_at.is_(None))
    )
    cluster = cluster_result.scalar_one_or_none()
    if not cluster:
        raise NotFoundError("关联集群不存在", message_key="errors.cluster.not_found")

    instance.status = InstanceStatus.rebuilding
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
        action=action,
        image_version=instance.image_version,
        status=DeployStatus.running,
        triggered_by=user_id,
        started_at=datetime.now(timezone.utc),
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)

    env_vars = _json.loads(instance.env_vars) if instance.env_vars else {}
    advanced = _json.loads(instance.advanced_config) if instance.advanced_config else None

    ctx = _DeployContext(
        record_id=record.id,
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
        api_server_url=cluster.api_server_url,
        org_id=org_id,
        compute_provider=instance.compute_provider,
        runtime=instance.runtime,
        force_pull=force_pull,
        action=action,
    )
    return record.id, ctx


async def execute_rebuild_pipeline(ctx: _DeployContext) -> None:
    """后台重建管道：从 DB 状态重建全部资源（不删除实例记录）。"""
    _apply_runtime_default_env(ctx)
    if ctx.compute_provider != "k8s":
        try:
            await _execute_via_compute_provider(ctx)
        finally:
            _unregister_deploy_task(ctx.record_id)
        return

    from app.core.deps import async_session_factory
    from app.services.config_service import get_config
    from app.services.runtime.registries.compute_registry import require_k8s_client

    steps = list(REBUILD_STEPS)
    total = len(steps)

    def _publish(step: int, step_name: str, *, status: str = "in_progress",
                 message: str = "", logs: list[str] | None = None) -> None:
        payload = DeployProgress(
            deploy_id=ctx.record_id,
            step=step,
            total_steps=total,
            current_step=step_name,
            status=status,
            message=message,
            percent=round(step / total * 100) if status in ("success", "failed") else round((step - 0.5) / total * 100),
            logs=logs,
        )
        if step == 1:
            payload.step_names = steps
        event_bus.publish("deploy_progress", payload.model_dump())

    try:
        await asyncio.sleep(0.3)
        async with async_session_factory() as db:
            cluster_result = await db.execute(
                select(Cluster).where(Cluster.id == ctx.cluster_id, Cluster.deleted_at.is_(None))
            )
            cluster = cluster_result.scalar_one()
            k8s = await require_k8s_client(cluster)
            labels = build_labels(ctx.name, ctx.instance_id, ctx.image_version)
            adapter = get_deploy_adapter()

            _publish(1, steps[0])

            # Namespace + ResourceQuota
            _publish(2, steps[1])
            ns_labels = adapter.get_namespace_labels(ctx.org_id)
            await k8s.ensure_namespace(ctx.namespace, extra_labels=ns_labels)
            quota = build_resource_quota(
                f"{ctx.namespace}-quota", ctx.namespace,
                cpu=ctx.quota_cpu, mem=ctx.quota_mem,
                storage=ctx.storage_size,
            )
            await k8s.create_or_skip(k8s.core.create_namespaced_resource_quota, ctx.namespace, quota)

            # ConfigMap
            _publish(3, steps[2])
            if ctx.env_vars:
                cm = build_configmap(f"{ctx.name}-config", ctx.namespace, ctx.env_vars, labels)
                await k8s.create_or_skip(k8s.core.create_namespaced_config_map, ctx.namespace, cm)

            # PVC
            _publish(4, steps[3])
            pvc_name = f"{ctx.name}-root-data"
            access_modes = [ctx.pvc_access_mode] if ctx.pvc_access_mode else None
            pvc = build_pvc(pvc_name, ctx.namespace, ctx.storage_size, ctx.storage_class, labels, access_modes=access_modes)
            await k8s.create_or_skip(k8s.core.create_namespaced_persistent_volume_claim, ctx.namespace, pvc)

            # Deployment
            _publish(5, steps[4])
            from app.services.registry_service import resolve_image_registry
            image_registry = await resolve_image_registry(db, ctx.runtime) or "openclaw"
            image = f"{image_registry}:{ctx.image_version}"

            from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY
            rt_spec = RUNTIME_REGISTRY.get(ctx.runtime)
            gw_port = rt_spec.gateway_port if rt_spec else 18789
            health_path = rt_spec.health_probe_path if rt_spec else "/healthz"
            readiness_path = rt_spec.readiness_probe_path if rt_spec else None

            from app.services.k8s.resource_builder import REGISTRY_SECRET_NAME, build_registry_secret
            registry_username = await get_config("registry_username", db)
            registry_password = await get_config("registry_password", db)
            pull_secret_name: str | None = None
            if registry_username and registry_password and image_registry:
                reg_secret = build_registry_secret(
                    ctx.namespace, image_registry, registry_username, registry_password,
                )
                await k8s.create_or_skip(k8s.core.create_namespaced_secret, ctx.namespace, reg_secret)
                pull_secret_name = REGISTRY_SECRET_NAME
            deployment = build_deployment(
                name=ctx.name, namespace=ctx.namespace, image=image,
                replicas=ctx.replicas, labels=labels,
                configmap_name=f"{ctx.name}-config" if ctx.env_vars else None,
                pvc_name=pvc_name,
                cpu_request=ctx.cpu_request, cpu_limit=ctx.cpu_limit,
                mem_request=ctx.mem_request, mem_limit=ctx.mem_limit,
                port=gw_port,
                env_vars=ctx.env_vars,
                advanced_config=ctx.advanced_config,
                image_pull_secret=pull_secret_name,
                health_probe_path=health_path,
                readiness_probe_path=readiness_path or health_path,
                has_init_script=rt_spec.has_init_script if rt_spec else True,
                needs_userns_sandbox=bool(
                    rt_spec and rt_spec.needs_userns_sandbox,
                ),
                # 同 tag 重新部署：Always 让 kubelet 去 registry 重新取，
                # 变化的 annotation 让 Deployment 认为 template 变了并滚动重建 Pod。
                # 两者缺一，patch 一个完全相同的 spec 什么都不会发生。
                image_pull_policy="Always" if ctx.force_pull else None,
                restarted_at=(
                    datetime.now(timezone.utc).isoformat() if ctx.force_pull else None
                ),
            )
            await k8s.apply(
                k8s.apps.create_namespaced_deployment,
                k8s.apps.patch_namespaced_deployment,
                ctx.namespace,
                ctx.name,
                deployment,
            )

            # Service
            _publish(6, steps[5])
            svc = build_service(ctx.name, ctx.namespace, labels, port=gw_port)
            await k8s.create_or_skip(k8s.core.create_namespaced_service, ctx.namespace, svc)

            # Ingress
            _publish(7, steps[6])
            ingress_base = await get_config("ingress_base_domain", db)
            subdomain_suffix = await get_config("ingress_subdomain_suffix", db)
            tls_secret = await get_config("tls_secret_name", db)
            has_proxy = bool(ctx.proxy_endpoint)
            tls_secret = adapter.get_tls_secret(tls_secret, has_proxy)
            if ingress_base:
                if subdomain_suffix:
                    ingress_host = f"{ctx.name}-{subdomain_suffix}.{ingress_base}"
                else:
                    ingress_host = f"{ctx.name}.{ingress_base}"
                ingress = build_ingress(
                    ctx.name, ctx.namespace, ingress_host, labels,
                    port=gw_port,
                    tls_secret_name=tls_secret,
                    ingress_class=cluster.ingress_class,
                )
                await k8s.create_or_skip(k8s.networking.create_namespaced_ingress, ctx.namespace, ingress)
                async with async_session_factory() as db2:
                    inst = (await db2.execute(
                        select(Instance).where(Instance.id == ctx.instance_id)
                    )).scalar_one()
                    inst.ingress_domain = ingress_host
                    await db2.commit()
                await adapter.setup_proxy(ctx, ingress_host)

            # NetworkPolicy
            _publish(8, steps[7])
            np_ingress_on = (await get_config("network_policy_ingress_enabled", db) or "true") != "false"
            np_egress_on = (await get_config("network_policy_egress_enabled", db) or "true") != "false"
            np_name = f"{ctx.name}-isolation"

            if not np_ingress_on and not np_egress_on:
                logger.info("NetworkPolicy disabled, skipping for %s", ctx.namespace)
                try:
                    await k8s.networking.delete_namespaced_network_policy(np_name, ctx.namespace)
                    logger.info("Cleaned up old NetworkPolicy %s/%s", ctx.namespace, np_name)
                except Exception:
                    pass
            else:
                peer_namespaces: list[str] = []
                if ctx.advanced_config and ctx.advanced_config.get("network", {}).get("peers"):
                    for pid in ctx.advanced_config["network"]["peers"]:
                        peer_result = await db.execute(
                            select(Instance).where(Instance.id == pid, Instance.deleted_at.is_(None))
                        )
                        peer_inst = peer_result.scalar_one_or_none()
                        if peer_inst:
                            peer_namespaces.append(peer_inst.namespace)

                policy = await _resolve_network_policy_settings(ctx, db)
                deny_cidrs = policy["deny_cidrs"]
                allow_ports = policy["allow_ports"]
                ingress_cidrs = policy["ingress_cidrs"]
                egress_allow_cidrs = policy["egress_allow_cidrs"]

                np = build_network_policy(
                    np_name, ctx.namespace, labels,
                    peer_namespaces,
                    org_id=adapter.get_network_policy_org_id(ctx.org_id),
                    egress_deny_cidrs=deny_cidrs,
                    egress_allow_ports=allow_ports,
                    egress_allow_cidrs=egress_allow_cidrs,
                    platform_namespace=settings.PLATFORM_NAMESPACE,
                    ingress_enabled=np_ingress_on,
                    egress_enabled=np_egress_on,
                    ingress_allow_cidrs=ingress_cidrs,
                    platform_host_endpoints=_collect_platform_host_endpoints(),
                )
                try:
                    await k8s.networking.create_namespaced_network_policy(ctx.namespace, np)
                except Exception:
                    try:
                        await k8s.networking.patch_namespaced_network_policy(
                            np_name, ctx.namespace, np)
                    except Exception:
                        logger.warning("NetworkPolicy create/patch failed for %s", ctx.namespace, exc_info=True)

            # Wait for Deployment ready
            _publish(9, steps[8])
            deployment_ready = False
            dep_status = {}
            for _tick in range(150):
                dep_status = await k8s.get_deployment_status(ctx.namespace, ctx.name)
                if dep_status.get("ready"):
                    deployment_ready = True
                    break
                await asyncio.sleep(2)

            rec_result = await db.execute(
                select(DeployRecord).where(DeployRecord.id == ctx.record_id, DeployRecord.deleted_at.is_(None))
            )
            record = rec_result.scalar_one()
            inst_result = await db.execute(
                select(Instance).where(Instance.id == ctx.instance_id, Instance.deleted_at.is_(None))
            )
            instance = inst_result.scalar_one()

            if deployment_ready:
                record.status = DeployStatus.success
                record.finished_at = datetime.now(timezone.utc)
                instance.status = InstanceStatus.running
                instance.available_replicas = dep_status.get("available_replicas", 0)
                await db.commit()

                # 与 deploy pipeline 对齐：重建成功后也要重新注入网关 / 默认工具 /
                # staffos 通道插件，否则重建出来的 Pod 没有 plugins.load.paths /
                # tools.allow，agent 看不到 staffos_knowledge 等工具。
                rebuild_adapter = _post_deploy_adapter(ctx.runtime)
                if rebuild_adapter is not None:
                    try:
                        await rebuild_adapter.ensure_post_deploy_config(instance, db)
                    except Exception as cfg_err:
                        logger.warning(
                            "重建后注入配置失败（非致命） [deploy_id=%s]: %s",
                            ctx.record_id, cfg_err, exc_info=True,
                        )

                _publish(total, "完成", status="success", message="重建成功")
                logger.info("重建成功: %s (namespace=%s)", ctx.name, ctx.namespace)
            else:
                record.status = DeployStatus.failed
                record.message = "重建超时: Deployment 未就绪"
                record.finished_at = datetime.now(timezone.utc)
                instance.status = InstanceStatus.failed
                await db.commit()
                _publish(total, "失败", status="failed", message="重建超时: Deployment 未就绪")
                logger.warning("重建超时: %s (namespace=%s)", ctx.name, ctx.namespace)

    except asyncio.CancelledError:
        logger.info("重建协程被取消: %s", ctx.name)
        return

    except Exception as e:
        logger.exception("重建失败: %s", ctx.name)
        try:
            async with async_session_factory() as db:
                rec = (await db.execute(
                    select(DeployRecord).where(DeployRecord.id == ctx.record_id, DeployRecord.deleted_at.is_(None))
                )).scalar_one()
                rec.status = DeployStatus.failed
                rec.message = str(e)[:500]
                rec.finished_at = datetime.now(timezone.utc)
                inst = (await db.execute(
                    select(Instance).where(Instance.id == ctx.instance_id, Instance.deleted_at.is_(None))
                )).scalar_one()
                inst.status = InstanceStatus.failed
                await db.commit()
        except Exception:
            logger.exception("更新重建失败状态时出错")
        _publish(total, "失败", status="failed", message=str(e)[:200])

    finally:
        _unregister_deploy_task(ctx.record_id)
