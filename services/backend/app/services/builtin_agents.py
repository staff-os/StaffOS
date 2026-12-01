"""内置智能体下发 —— 开箱即用的那批 AI 员工从哪来。

平台在 ``app/presets/agent_templates/`` 里预置了一批智能体模板，seed 时写进
``instance_templates``。本模块把这些模板变成**真正跑起来的实例**：全部客居在一
个共享的 qwenpaw 宿主容器里（``instance_carrier`` 的 attach 模式），秒级上线，
不各自占容器。方案与实测数据见 ``docs/内置智能体开箱即用方案.md``。

三条语义（同上文档 §3.1）：

- **归属与可见性**：``created_by`` 取种子超管，``agent_visibility='global'`` 让
  所有人只读可见（非成员在 ``workbench_service._role_of`` 里拿 ``guest``）；
- **删了不复活**：已下发过的模板 slug 记在 ``system_config``，只对不在清单里的
  slug 下发。既支持「以后新增模板补发」，又保证用户删掉的不会自己回来；
  **例外**：部署管线失败导致实例被软删除的，autoheal 会清理清单并重试——
  「管线失败要复活」与「用户删除不复活」并存；
- **``is_builtin``**：区分「平台下发的」与「用户按同一模板自建的」——两者
  ``template_slug`` 相同，只有这一位能分开。

**通用助手是这批里的特例。** 它是统一工作入口的分派者本体，
``auto_dispatch_enabled`` 必须为 ``False``：进了候选池，分诊就可能把活派给它
自己，父流里会出现「通用助手把任务交给通用助手」。它对用户可见、可单聊，但不
参与被派活。其余内置员工反过来——平台背书的那批理应进候选池，一律置 ``True``。

**生命周期**：首启初始化触发一次，存量部署由后端启动的 :func:`autoheal` 补上
（``settings.BUILTIN_AGENTS_AUTO_DEPLOY``）。宿主容器要拉镜像、要启动，整个过
程分钟级，因此下发一律走后台任务，不占用户的请求。
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets as _secrets

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import not_deleted
from app.models.cluster import Cluster
from app.models.instance import Instance, InstanceStatus
from app.models.instance_template import InstanceTemplate
from app.models.user import User
from app.services import instance_gateway_token

logger = logging.getLogger(__name__)

# ── 宿主 ────────────────────────────────────────────
HOST_NAME = "内置智能体宿主"
HOST_SLUG_PREFIX = "builtin-host-"
HOST_RUNTIME = "qwenpaw"
HOST_DESCRIPTION = (
    "承载内置智能体的共享容器。它没有业务身份，不进选人列表、不参与自动路由，"
    "删除或重建前必须先处理掉里面的内置智能体。"
)

# 宿主容器由 docker-compose.yml 托管时，打在 ``env_vars`` 里的来源标记。
# 用 env_vars（现成的 JSON 文本列）而不是新加一列：这只是给运维看的来源标注，
# 换不来一次迁移的代价。
COMPOSE_MANAGED_KEY = "SHARED_HOST_MANAGED_BY"
COMPOSE_MANAGED_VALUE = "compose"


def is_compose_managed(host: Instance) -> bool:
    """这个宿主归编排管，还是后端自己建的。

    **两个来源，取或**：部署方**当下的声明**（配了 ``SHARED_HOST_URL`` 就是按普通
    服务对待），以及 ``env_vars`` 里那个持久化标记。声明优先是因为它立刻生效——不必
    等下一轮 :func:`reconcile_hosts` 把标记写进去，``rebuild_broken_hosts`` 就已经
    不会去动 compose 的服务了；标记留着是因为存量部署可能还没配 URL，那种情况下
    P3 写进去的标记仍是唯一的判据。

    **这类宿主不连隧道**，是设计如此而非故障：它没有后端生成的 ``instance_id`` /
    ``token``，也不需要——管 agent 直连引擎网关，读写文件走宿主机上的数据目录，而
    客居实例各自带着**自己的**身份连隧道。所以对它，「隧道未连接」是常态，管理页
    不该按故障渲染。
    """
    from app.services import shared_host

    if shared_host.is_service_managed(host.slug):
        return True
    if not host.env_vars:
        return False
    try:
        parsed = json.loads(host.env_vars)
    except ValueError:
        return False
    if not isinstance(parsed, dict):
        return False
    return parsed.get(COMPOSE_MANAGED_KEY) == COMPOSE_MANAGED_VALUE


async def _host_facts(slug: str, runtime: str) -> dict | None:
    """宿主当前的事实：在不在跑、什么版本、发布在哪个端口、归谁管。

    两个来源，按部署形态分流：

    - **按服务对待**（配了 ``SHARED_HOST_URL``）：HTTP 探它。服务活着的定义就是它
      响应请求——比容器的 ``State.Running`` 更接近调用方真正关心的事（容器在跑但引擎
      卡死时，``inspect`` 会说一切正常）；版本由引擎自报，端口读部署声明。全程不碰
      docker，因此**不需要容器名**。
    - **其余**（K8s、后端自建的容器、存量部署没配 URL）：仍走 ``docker inspect``。

    返回 ``None`` = 探不到这台宿主（容器不存在 / docker 不可用），调用方一律「什么都
    不做」。探得到但没在跑是 ``running=False``，两者处置不同。
    """
    from app.services import shared_host
    from app.services.runtime.compute.docker_provider import (
        BACKEND_COMPOSE_SERVICE,
        inspect_container,
    )
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY

    if shared_host.is_service_managed(slug):
        facts = await shared_host.probe_facts(slug)
        if facts is None:
            return None
        return {**facts, "compose_managed": True}

    rt_spec = RUNTIME_REGISTRY.get(runtime or HOST_RUNTIME)
    gw_port = rt_spec.gateway_port if rt_spec else 8088
    info = await inspect_container(slug, container_port=gw_port)
    if info is None:
        return None
    image = info["image"]
    return {
        "running": info["running"],
        "image_version": image.rsplit(":", 1)[-1] if ":" in image else "latest",
        "host_port": info["host_port"],
        "compose_managed": info["compose_service"] != BACKEND_COMPOSE_SERVICE,
    }

# ── 客居实例 ────────────────────────────────────────
# 模板 slug 在 instance_templates 里唯一，加前缀后在 instances 里也不会跟用户
# 自建的同名实例撞上（uq_instances_slug_active 是活行唯一）。
INSTANCE_SLUG_PREFIX = "builtin-"

# 通用助手的模板 slug。它的特殊之处见模块头注释。
GENERAL_ASSISTANT_TEMPLATE_SLUG = "general-assistant"

# 已下发过的模板 slug 清单（JSON 数组）。「删了不复活」全靠它。
PROVISIONED_CONFIG_KEY = "builtin_agents_provisioned"

# 等宿主就绪的上限。attach 本身是秒级的，这段时间几乎全花在宿主拉镜像 + 首次
# 启动上；超时就放弃本轮，下次后端启动时 autoheal 会再来一遍。
_HOST_READY_TIMEOUT_S = 900.0
_HOST_POLL_INTERVAL_S = 5.0

# 同一进程内只允许一轮下发。首启向导与启动自愈可能前后脚触发，两轮并行会对着
# 同一批模板重复建实例（唯一索引挡得住，但会留下一串失败的部署记录）。
_provision_lock = asyncio.Lock()


# ── 查询 ────────────────────────────────────────────


async def list_hosts(db: AsyncSession) -> list[Instance]:
    """全部共享宿主，按创建顺序。

    实现在 ``instance_carrier`` —— 自建实例默认 attach 之后，宿主承载的不再只有
    内置智能体，「哪些是宿主」是载体解析的问题，不是内置下发的问题。这里留个转发
    是因为宿主的**生命周期**（建、判废、重建）仍归本模块管。
    """
    from app.services.instance_carrier import list_shared_hosts

    return await list_shared_hosts(db)


async def list_builtin(db: AsyncSession) -> list[Instance]:
    """全部内置智能体（不含宿主）。"""
    return list((await db.execute(
        select(Instance).where(
            Instance.is_builtin.is_(True),
            Instance.is_builtin_host.is_(False),
            not_deleted(Instance),
        ).order_by(Instance.created_at.asc())
    )).scalars().all())


async def find_general_assistant(db: AsyncSession) -> Instance | None:
    """通用助手实例。统一工作入口的 ``self`` 分支要把活交给它。"""
    return (await db.execute(
        select(Instance).where(
            Instance.is_builtin.is_(True),
            Instance.template_slug == GENERAL_ASSISTANT_TEMPLATE_SLUG,
            not_deleted(Instance),
        ).limit(1)
    )).scalars().first()


async def _provisioned_slugs(db: AsyncSession) -> list[str]:
    from app.services import config_service

    raw = await config_service.get_config(PROVISIONED_CONFIG_KEY, db)
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except ValueError:
        logger.warning("内置智能体已下发清单不是合法 JSON，按空清单处理: %r", raw[:200])
        return []
    return [s for s in value if isinstance(s, str)] if isinstance(value, list) else []


async def _mark_provisioned(db: AsyncSession, template_slug: str) -> None:
    """把模板记进已下发清单。**下发成功后立刻写**，不等部署管线跑完 ——
    管线失败留下的是一个 ``failed`` 实例，该由用户删或运维重建，不该被下次启动
    当成「还没发过」再发一遍。
    """
    from app.services import config_service

    slugs = await _provisioned_slugs(db)
    if template_slug in slugs:
        return
    slugs.append(template_slug)
    await config_service.set_config(
        PROVISIONED_CONFIG_KEY, json.dumps(slugs, ensure_ascii=False), db,
    )


async def list_pending(db: AsyncSession) -> list[InstanceTemplate]:
    """尚未下发的平台模板。通用助手排在最前 —— 它是统一工作入口的门面，
    早一分钟上线，用户就早一分钟有人可聊。
    """
    done = set(await _provisioned_slugs(db))
    rows = (await db.execute(
        select(InstanceTemplate).where(
            InstanceTemplate.author == "platform",
            InstanceTemplate.is_published.is_(True),
            not_deleted(InstanceTemplate),
        ).order_by(InstanceTemplate.sort_order.asc())
    )).scalars().all()
    pending = [t for t in rows if t.slug not in done]
    pending.sort(key=lambda t: t.slug != GENERAL_ASSISTANT_TEMPLATE_SLUG)
    return pending


# ── 宿主的下发 ──────────────────────────────────────


async def _pick_cluster(db: AsyncSession) -> Cluster | None:
    """优先 docker（CE 单机形态），否则取最早建的那个。"""
    clusters = (await db.execute(
        select(Cluster).where(not_deleted(Cluster)).order_by(Cluster.created_at.asc())
    )).scalars().all()
    if not clusters:
        return None
    for c in clusters:
        if c.compute_provider == "docker":
            return c
    return clusters[0]


async def _image_version(db: AsyncSession) -> str:
    from app.models.engine_version import EngineVersion

    ev = (await db.execute(
        select(EngineVersion).where(
            EngineVersion.runtime == HOST_RUNTIME,
            EngineVersion.is_default.is_(True),
            not_deleted(EngineVersion),
        ).limit(1)
    )).scalars().first()
    return ev.image_tag if ev else "v2.0.1"


async def _host_spec(db: AsyncSession):
    """宿主容器的规格。管理员改过 ``instance_spec_presets`` 就按他改的来。

    规格按**并发对话数**定而非按 agent 个数定：per-agent 的常驻内存实测在噪声
    内（同一个 Python 进程、同一个事件循环），真吃资源的是执行中的工具子进程。
    """
    from app.core.config import settings
    from app.schemas.spec_preset import (
        DEFAULT_SPEC_PRESETS,
        SPEC_PRESET_CONFIG_KEY,
        SpecPresetInput,
        derive_preset,
    )
    from app.services import config_service

    presets = DEFAULT_SPEC_PRESETS
    raw = await config_service.get_config(SPEC_PRESET_CONFIG_KEY, db)
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list) and parsed:
                presets = parsed
        except ValueError:
            logger.warning("规格预设配置解析失败，按内置默认值下发宿主")

    wanted = settings.BUILTIN_AGENTS_HOST_SPEC
    chosen = next((p for p in presets if p.get("key") == wanted), None)
    if chosen is None:
        # 配错档位名不该让整个下发停摆，退回最后一档（默认清单里是 large）
        chosen = presets[-1]
        logger.warning(
            "BUILTIN_AGENTS_HOST_SPEC=%s 不在规格预设里，改用 %s",
            wanted, chosen.get("key"),
        )
    return derive_preset(SpecPresetInput(**chosen))


async def _claim_host(
    db: AsyncSession, admin: User, cluster: Cluster, slug: str, name: str,
) -> Instance | None:
    """认领 compose 起好的宿主容器，把 ``instances`` 里对应的那一行补上。

    职责划分见方案 §5：**容器归 compose，记录归后端**。compose 保证得了容器在，
    保证不了 ``instances`` 表里那一行在，而 ``host_instance_id`` 外键指的是那一行；
    反过来后端也不该去 ``docker compose up`` 一个 compose 已经声明了的服务。各管
    一半，就不会出现「容器在但记录没了」或反过来的孤儿状态。

    返回 ``None`` 表示没认领到（容器不存在或没在跑），调用方回落到自建。**认领之前
    必须确认容器真的在**：留下一行指向空气的宿主比没有宿主更糟——客居实例会正常挂
    上去，然后每一次对话和文件读写都失败，而列表里看着一切正常。

    仅用于 docker 形态。K8s 没有 compose，宿主仍由后端创建。
    """
    from app.core.config import settings
    from app.services import project_service

    facts = await _host_facts(slug, HOST_RUNTIME)
    if facts is None:
        logger.info("共享宿主 %s 探不到，本轮不认领", slug)
        return None
    if not facts["running"]:
        logger.warning("共享宿主 %s 在，但没跑起来，本轮不认领", slug)
        return None

    host_port = facts["host_port"]
    preset = await _host_spec(db)

    # 版本以**实际在跑的**为准，不查 EngineVersion 表：静态化之后引擎版本由 compose
    # 的 image tag 决定，管理页显示的必须是真相而不是平台的期望值。
    image_version = facts["image_version"]

    # 归谁管由**实际来源**决定，而不是「走到这里就一定是 compose 的」：宿主行被删但
    # 后端自建的容器还在时，认领同样是对的处置（把行补回来指向它），只是那种容器仍归
    # 后端管——标记打错会让它此后再也修不了。
    env_vars: dict[str, str] = {}
    if facts["compose_managed"]:
        env_vars[COMPOSE_MANAGED_KEY] = COMPOSE_MANAGED_VALUE
    if host_port:
        # 写进 env_vars 端口分配才会避开它：新建独占实例扫的正是这一列
        env_vars["DOCKER_HOST_PORT"] = host_port

    instance = Instance(
        name=name,
        slug=slug,
        cluster_id=cluster.id,
        namespace=f"docker-{slug}",
        image_version=image_version,
        replicas=1,
        cpu_request=preset.cpu_request,
        cpu_limit=preset.cpu_limit,
        mem_request=preset.mem_request,
        mem_limit=preset.mem_limit,
        storage_class=None,
        storage_size=f"{preset.storage}Gi",
        service_type="docker",
        ingress_domain=(
            f"{settings.DOCKER_INSTANCE_HOST or 'localhost'}:{host_port}"
            if host_port else None
        ),
        compute_provider="docker",
        proxy_token=_secrets.token_hex(24),
        **instance_gateway_token.issue_fields(),
        env_vars=json.dumps(env_vars),
        runtime=HOST_RUNTIME,
        # 容器已经在跑了，没有部署管线要等，直接 running
        status=InstanceStatus.running,
        created_by=admin.id,
        project_id=await project_service.resolve_project_id(db, admin, None),
        is_builtin=True,
        is_builtin_host=True,
        agent_display_name=HOST_NAME,
        agent_description=HOST_DESCRIPTION,
        auto_dispatch_enabled=False,
    )
    db.add(instance)
    await db.commit()
    await db.refresh(instance)
    logger.info(
        "已认领现有的共享宿主: slug=%s instance=%s 引擎版本=%s 托管方=%s",
        slug, instance.id, image_version,
        "compose" if COMPOSE_MANAGED_KEY in env_vars else "后端",
    )

    # 供应商密钥是**容器级**的（.qwenpaw/.secret/providers），原本由部署管线在建完
    # 容器后写一遍。认领这条路没有管线，不补这一下宿主里所有 agent 都没模型可用。
    # 只在首次认领时做：往后 LLM key 变更有自己的下发路径。
    try:
        from app.services.llm_config_service import sync_runtime_llm_config
        await sync_runtime_llm_config(instance, db)
    except Exception as exc:  # noqa: BLE001 — 同部署管线：非致命，可在管理后台重试
        logger.warning(
            "认领宿主 %s 后同步 LLM 配置失败（非致命）: %s", slug, exc, exc_info=True,
        )

    return instance


async def _sync_host_facts(host: Instance, db: AsyncSession) -> None:
    """核对已有宿主行，跟实际情况不符的字段改过来。

    存量部署切静态化走的正是这条路：宿主被换成 compose 托管的那一个（``docker rm``
    掉后端建的、``docker compose up`` 起 shared-host——数据在 bind mount 里，换容器
    不丢），而 ``instances`` 里那一行还是**旧容器**的样子。三处必须跟着走：

    - **托管来源标记**：不改的话 :func:`rebuild_broken_hosts` 仍以为自己有权重建它，
      一次自愈就把 compose 声明的服务顶掉了。反向（改回后端自建）同样成立；
    - **端口 / 对外地址**：``ingress_domain`` 是管理页上给人看的访问地址。旧容器的
      端口上现在没人监听，照着它去访问只会白跑一趟；
    - **引擎版本**：静态化之后版本由 compose 的 image tag 决定，管理页显示的必须是
      实际在跑的那个，而不是平台的期望值。

    探不到时**什么都不做**：那可能只是 docker 或网络一时不可用，凭这个清掉标记会让
    重建逻辑立刻去动 compose 的服务。宁可信息暂时旧着。
    """
    from app.core.config import settings

    facts = await _host_facts(host.slug, host.runtime or HOST_RUNTIME)
    if facts is None:
        return

    try:
        env_vars = json.loads(host.env_vars) if host.env_vars else {}
    except ValueError:
        env_vars = {}
    if not isinstance(env_vars, dict):
        env_vars = {}

    changed: list[str] = []

    should_be_compose = facts["compose_managed"]
    if should_be_compose != is_compose_managed(host):
        if should_be_compose:
            env_vars[COMPOSE_MANAGED_KEY] = COMPOSE_MANAGED_VALUE
        else:
            env_vars.pop(COMPOSE_MANAGED_KEY, None)
        host.env_vars = json.dumps(env_vars)
        changed.append(f"托管方={'compose' if should_be_compose else '后端'}")

    host_port = facts["host_port"]
    if host_port and env_vars.get("DOCKER_HOST_PORT") != host_port:
        env_vars["DOCKER_HOST_PORT"] = host_port
        host.env_vars = json.dumps(env_vars)
        # 与 _claim_host 保持同一算法，免得认领与核对两条路给出不同的对外地址
        host.ingress_domain = f"{settings.DOCKER_INSTANCE_HOST or 'localhost'}:{host_port}"
        changed.append(f"端口={host_port}")

    image_version = facts["image_version"]
    if image_version and host.image_version != image_version:
        host.image_version = image_version
        changed.append(f"引擎版本={image_version}")

    if not changed:
        return

    await db.commit()
    logger.info("共享宿主 %s 的记录已按实际情况同步：%s", host.slug, "、".join(changed))


async def reconcile_hosts(db: AsyncSession) -> None:
    """把所有 docker 形态宿主的记录跟容器对齐。永不抛异常。

    :func:`ensure_hosts` 里也做这件事，但它够不着最常见的那种部署：模板全下发过、
    没有孤儿、宿主行也在，``_provision_all_inner`` 直接提前 return，根本走不到
    ``ensure_hosts``。而「容器被换成 compose 托管的那一个」恰恰只发生在这种存量
    部署上——升级完什么都不做的话，记录会一直停在旧容器的样子。
    """
    for host in await list_hosts(db):
        if host.compute_provider != "docker":
            continue
        try:
            await _sync_host_facts(host, db)
        except Exception as exc:  # noqa: BLE001 — 核对失败不该拖垮自愈
            logger.warning("共享宿主 %s 记录核对失败（非致命）: %s", host.slug, exc, exc_info=True)


async def ensure_hosts(db: AsyncSession, admin: User) -> tuple[list[Instance], str]:
    """确保 ``BUILTIN_AGENTS_HOST_COUNT`` 个宿主都在，返回 ``(宿主列表, 说明)``。

    幂等：已存在的直接复用。缺的那些有两条来路——docker 形态优先**认领**
    ``docker-compose.yml`` 起好的容器（``SHARED_HOST_STATIC``，方案 §5），认领不到
    才**自建**。自建是异步的：本函数只建 Instance + DeployRecord，容器由后台管线
    拉起来，返回时新建的宿主多半还是 ``creating``；认领则是同步完成的，返回时
    已经是 ``running``。
    """
    from app.core.config import settings
    from app.schemas.deploy import DeployRequest
    from app.services import deploy_service

    existing = {inst.slug: inst for inst in await list_hosts(db)}
    count = max(1, settings.BUILTIN_AGENTS_HOST_COUNT)
    hosts: list[Instance] = []
    created = 0
    claimed = 0

    for idx in range(1, count + 1):
        slug = f"{HOST_SLUG_PREFIX}{idx}"
        if slug in existing:
            host = existing[slug]
            # 行还在不等于容器还是原来那个。认领分支根本走不到（行已存在），所以
            # 存量部署换成 compose 托管之后，记录只能在这里跟容器对齐。
            if host.compute_provider == "docker":
                await _sync_host_facts(host, db)
            hosts.append(host)
            continue

        cluster = await _pick_cluster(db)
        if cluster is None:
            return hosts, "没有可用集群，无法部署内置智能体宿主"

        host_name = HOST_NAME if count == 1 else f"{HOST_NAME} {idx}"

        # 静态化：容器归 compose，后端只认领记录。认领不到就往下走自建 —— 存量部署
        # 升级上来时 compose 文件多半还是旧的（没有 shared-host 服务），这条回落让
        # 它们的行为跟静态化之前完全一致，代价只是日志里一条 warning。
        if settings.SHARED_HOST_STATIC and cluster.compute_provider == "docker":
            host = await _claim_host(db, admin, cluster, slug, host_name)
            if host is not None:
                hosts.append(host)
                claimed += 1
                continue

            # **按服务对待的宿主，认领不到也绝不自建。** 自建会起一个容器，bind mount
            # 指着同一个数据目录（${STAFFOS_DATA_DIR}/<slug>/data）——compose 那个
            # 服务一旦起来，两个引擎进程同时读写同一份 config.json / history.db，那是
            # 数据损坏，比「暂时没有宿主」严重得多。这类宿主的正确处置只有一个：
            # 让编排把它拉起来。
            from app.services import shared_host
            if shared_host.is_service_managed(slug):
                logger.error(
                    "共享宿主 %s 探不通（SHARED_HOST_URL=%s）。它按普通服务对待，"
                    "后端不会自建——自建会和它抢同一个数据目录。"
                    "请在部署目录执行 docker compose up -d shared-host。",
                    slug, shared_host.gateway_url_for(slug),
                )
                return hosts, f"共享宿主 {slug} 的服务没起来，请执行 docker compose up -d shared-host"

            logger.warning(
                "共享宿主 %s 没能认领到 compose 托管的容器，回落为后端自建。"
                "要走静态化，确认 docker-compose.yml 里有 shared-host 服务、"
                "backend 配了 SHARED_HOST_URL，且服务已经 up。",
                slug,
            )

        preset = await _host_spec(db)
        req = DeployRequest(
            cluster_id=cluster.id,
            name=host_name,
            slug=slug,
            runtime=HOST_RUNTIME,
            image_version=await _image_version(db),
            cpu_request=preset.cpu_request,
            cpu_limit=preset.cpu_limit,
            mem_request=preset.mem_request,
            mem_limit=preset.mem_limit,
            quota_cpu=preset.quota_cpu,
            quota_mem=preset.quota_mem,
            storage_size=f"{preset.storage}Gi",
            # 宿主必须独占容器 —— 它就是那个容器。不声明的话，自建默认 attach
            # 的策略会把第 2 个宿主挂进第 1 个宿主里（链式寄生）
            dedicated=True,
        )
        try:
            deploy_id, ctx = await deploy_service.deploy_instance(req, admin, db)
        except IntegrityError:
            # 并发下另一路已经建好，或 slug 被普通实例占了
            await db.rollback()
            again = {i.slug: i for i in await list_hosts(db)}
            if slug in again:
                hosts.append(again[slug])
                continue
            return hosts, f"标识 '{slug}' 已被占用，请先重命名同名实例"
        except Exception as exc:  # noqa: BLE001 — 一个宿主建不起来不该拖垮其余
            logger.warning("内置智能体宿主 %s 部署失败: %s", slug, exc, exc_info=True)
            return hosts, f"宿主 {slug} 部署失败：{exc}"

        inst = await db.get(Instance, ctx.instance_id)
        if inst is None:
            return hosts, "部署记录已建，但宿主实例查不到"
        inst.is_builtin = True
        inst.is_builtin_host = True
        inst.agent_display_name = HOST_NAME
        inst.agent_description = HOST_DESCRIPTION
        inst.auto_dispatch_enabled = False
        await db.commit()

        task = asyncio.create_task(
            deploy_service.execute_deploy_pipeline(ctx),
            name=f"builtin-host-{deploy_id}",
        )
        deploy_service.register_deploy_task(deploy_id, task)
        logger.info("内置智能体宿主部署已提交: slug=%s instance=%s", slug, inst.id)
        hosts.append(inst)
        created += 1

    parts = []
    if claimed:
        parts.append(f"认领 {claimed} 个")
    if created:
        parts.append(f"新建 {created} 个")
    return hosts, "、".join(parts) if parts else "已存在"


async def list_orphaned_guests(db: AsyncSession) -> list[Instance]:
    """「宿主已经不在了」的客居实例。

    宿主被删（或部署管线失败把它软删了）之后，客居实例的 ``host_instance_id``
    还指着那一行。``resolve_carrier`` 对这种实例一律抛 ``host_missing`` ——
    文件读写、终端、健康探测全线不可用，但实例在列表里看着是正常的。

    **不限内置**：自建实例默认 attach 之后，宿主没了会把全平台的智能体一起变成
    孤儿。只捞内置的等于把自建的那批留在原地——它们既不会自愈，也走不了
    ``rebuild_instance``（那条路明确拒绝客居），等于没有任何恢复手段。
    """
    guests = list((await db.execute(
        select(Instance).where(
            Instance.host_instance_id.is_not(None),
            not_deleted(Instance),
        ).order_by(Instance.created_at.asc())
    )).scalars().all())
    if not guests:
        return []

    live_host_ids = {h.id for h in await list_hosts(db)}
    return [g for g in guests if g.host_instance_id not in live_host_ids]


async def reattach_orphans() -> int:
    """把孤儿客居实例重新挂到可用宿主上，返回成功挂回的个数。

    **重挂而不是删了重发**：实例 id 被工作台会话、群组绑定、成员关系引用着，
    删掉等于把用户的历史一起丢了。容器里的工作区数据确实随旧宿主没了，但那部分
    本来就要重建 —— attach 管线会在新容器里重新 create_agent、装技能、写人设。

    串行执行，理由同 :func:`provision_one`：一批 agent 进的是同一个宿主容器，
    并发改同一份配置不安全。每一位的同步阶段用一个短会话，管线（分钟级）在会话
    之外等 —— 攥着连接空转会把连接池耗干。
    """
    from app.core.deps import async_session_factory
    from app.services import deploy_service

    async with async_session_factory() as db:
        orphan_ids = [g.id for g in await list_orphaned_guests(db)]
    if not orphan_ids:
        return 0

    logger.info("发现 %d 个孤儿客居实例，准备重新挂回宿主", len(orphan_ids))
    ok = 0
    for guest_id in orphan_ids:
        ctx = None
        try:
            async with async_session_factory() as db:
                admin = await _find_admin(db)
                # 每轮重新挑宿主：多宿主时按客居数摊平
                host = await pick_host(db)
                if admin is None or host is None:
                    logger.warning("孤儿归位中止：没有可接客的宿主")
                    break
                _deploy_id, ctx = await deploy_service.reattach_instance(
                    guest_id, host, admin.id, db,
                )
        except Exception as exc:  # noqa: BLE001 — 一个挂不回不该拖垮其余
            logger.warning("客居实例 %s 重挂失败: %s", guest_id, exc, exc_info=True)
            continue

        try:
            await deploy_service.execute_deploy_pipeline(ctx)
            ok += 1
            logger.info("客居实例 %s 已重新挂回宿主", guest_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("客居实例 %s 重挂管线异常: %s", guest_id, exc, exc_info=True)

    return ok


# 宿主状态异常到「容器多半已经没了」的程度，autoheal 会触发一次重建。
# creating / deploying / restarting 这些过渡态不算 —— 那是正在进行的部署。
_HOST_BROKEN_STATUSES = frozenset({InstanceStatus.failed})


def _host_is_broken(host: Instance) -> bool:
    """宿主的容器是不是已经没了。

    两个信号缺一不可地都要看：

    - ``status == failed``：部署半路失败留下的；
    - ``status == running`` 但 ``health_status == unhealthy``：容器被 ``docker rm``
      掉的典型形态。健康检查只改 ``health_status``、从不回写 ``status``
      （见 ``instance_health_checker._update_if_changed``），只认 ``status`` 会把这
      一类整个漏掉 —— 而它恰恰是「宿主被删」最常见的样子。

    ``unknown`` 不算：部署宽限期内的实例会被软化成它，那时候容器正在起。
    """
    if host.status in _HOST_BROKEN_STATUSES:
        return True
    return (
        host.status in (InstanceStatus.running, InstanceStatus.learning)
        and host.health_status == "unhealthy"
    )


async def rebuild_broken_hosts(db: AsyncSession, admin: User) -> int:
    """宿主行还在、但容器已经垮了的，重建它的容器资源。返回触发的个数。

    与「宿主行被删」互补：那种情况由 :func:`ensure_hosts` 建一个新的，这里管的是
    ``docker rm`` 掉容器 / 部署半路失败留下的行 —— 行还在，``ensure_hosts`` 就认为
    宿主已存在，不会去碰它。
    """
    from app.services import deploy_service

    # compose 托管的宿主**不进这个集合**，而不是进来之后再逐个跳过：重建对它们不是
    # 「这次先不做」，是压根不适用。rebuild_instance 会先 docker rm -f 掉容器、再按
    # 后端自己的 compose 文件建一个，等于把编排声明的服务顶掉。这类宿主的自愈本来就
    # 在编排手里（restart: unless-stopped），真没了也是一条 up -d 的事。
    all_hosts = await list_hosts(db)
    for host in all_hosts:
        if _host_is_broken(host) and is_compose_managed(host):
            logger.warning(
                "共享宿主 %s 探不通，但它归编排管，后端不重建它。"
                "恢复方式：在部署目录执行 docker compose up -d shared-host",
                host.slug,
            )
    broken = [h for h in all_hosts if _host_is_broken(h) and not is_compose_managed(h)]
    if not broken:
        return 0

    triggered = 0
    for host in broken:
        # 宿主身上还挂着客居时 rebuild_instance 会拒绝（重建会毁掉邻居数据）。
        # 这种情况交给下面的孤儿重挂流程：先让 ensure_hosts 起一个新宿主。
        try:
            deploy_id, ctx = await deploy_service.rebuild_instance(
                host.id, admin.id, db,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("内置宿主 %s 重建跳过: %s", host.slug, exc)
            continue

        task = asyncio.create_task(
            deploy_service.execute_rebuild_pipeline(ctx),
            name=f"builtin-host-rebuild-{deploy_id}",
        )
        deploy_service.register_deploy_task(deploy_id, task)
        logger.info("内置宿主 %s 重建已提交: deploy=%s", host.slug, deploy_id)
        triggered += 1

    return triggered


async def pick_host(db: AsyncSession) -> Instance | None:
    """挑一个能接客的宿主。实现在 ``instance_carrier``，理由同 :func:`list_hosts`。"""
    from app.services.instance_carrier import pick_shared_host

    return await pick_shared_host(db)


async def _wait_any_host_ready() -> str | None:
    """轮询等到有宿主能接客，返回它的 id。

    每轮开一个短会话 —— 状态是后台部署管线在另一个会话里改的，握着同一个会话不
    放只会一直读到自己那份快照。返回 id 而不是实例对象，避免调用方拿着一个已经
    脱离会话的行。
    """
    from app.core.deps import async_session_factory

    waited = 0.0
    while waited < _HOST_READY_TIMEOUT_S:
        async with async_session_factory() as db:
            host = await pick_host(db)
            if host is not None:
                return host.id
        await asyncio.sleep(_HOST_POLL_INTERVAL_S)
        waited += _HOST_POLL_INTERVAL_S
    return None


# ── 内置智能体的下发 ────────────────────────────────


async def provision_one(
    db: AsyncSession, admin: User, host: Instance, tpl: InstanceTemplate,
) -> tuple[Instance | None, str, asyncio.Task | None]:
    """按模板下发一个内置智能体，attach 到 *host*。

    返回 ``(实例, 说明, 部署管线任务)``；实例为 None 表示这次没发成。同步阶段只
    建 Instance + DeployRecord，返回时实例还是 ``deploying``。

    **管线任务交给调用方 await**，而不是在这里 fire-and-forget：一批内置智能体
    进的是同一个宿主容器，而建 agent 走的是引擎的 ``POST /api/agents``——十个请求
    同时去改同一份 ``config.json``，能不能不打架取决于引擎内部有没有锁，平台这边
    不该赌。串行还顺带避免十份技能同时装，把宿主压垮。
    """
    from app.schemas.deploy import DeployRequest
    from app.services import deploy_service
    from app.services.agent_template_service import apply_identity, load_spec

    slug = f"{INSTANCE_SLUG_PREFIX}{tpl.slug}"
    existing = (await db.execute(
        select(Instance).where(Instance.slug == slug, not_deleted(Instance)).limit(1)
    )).scalars().first()
    if existing is not None:
        # 清单丢了但实例还在（改过 system_config、或上一轮写清单前崩了）
        await _mark_provisioned(db, tpl.slug)
        return existing, "已存在", None

    is_general = tpl.slug == GENERAL_ASSISTANT_TEMPLATE_SLUG
    req = DeployRequest(
        cluster_id=host.cluster_id,
        name=tpl.name,
        slug=slug,
        runtime=host.runtime,
        template_id=tpl.id,
        host_instance_id=host.id,
        # agent_key 直接用模板 slug：宿主里一个模板只会有一个内置实例，
        # 且它同时是 .qwenpaw/workspaces/ 下的目录名，可读性比 uuid 强得多
        agent_key=tpl.slug,
        # LLM 不单独下发：供应商密钥是容器级的，由宿主统一维护，客居写一遍
        # 只会覆盖邻居的配置（见 _deploy_instance_attached 的注释）
        llm_configs=None,
    )
    try:
        deploy_id, ctx = await deploy_service.deploy_instance(req, admin, db)
    except IntegrityError:
        await db.rollback()
        again = (await db.execute(
            select(Instance).where(Instance.slug == slug, not_deleted(Instance)).limit(1)
        )).scalars().first()
        if again is not None:
            return again, "已存在", None
        return None, f"标识 '{slug}' 已被占用", None

    inst = await db.get(Instance, ctx.instance_id)
    if inst is None:
        return None, "部署记录已建，但实例查不到", None

    inst.is_builtin = True
    # 全局可见 = 所有人只读可用。内置员工是平台设施，不属于某个人
    inst.agent_visibility = "global"
    # 通用助手是分派者本体，进候选池会导致它把活派给自己（模块头注释）；
    # 其余内置员工是平台背书的那批，理应进候选池
    inst.auto_dispatch_enabled = not is_general
    # 主动跟进默认全部关闭，需用户在记忆 Tab 中手动开启
    inst.proactive_enabled = False
    inst.template_slug = tpl.slug
    inst.template_version = tpl.version

    # 人设字段在建行的这一刻就填好：能力画像的输入全在库里，不需要容器在线，
    # 于是宿主还在拉镜像时，分诊已经能把这位算进候选（方案文档 §3.2）。
    # apply_identity 只填空不覆盖，部署末尾的 apply_spec_to_instance 不会冲突。
    spec = load_spec(tpl)
    if spec is not None:
        apply_identity(inst, spec)
    await db.commit()

    await _mark_provisioned(db, tpl.slug)

    task = asyncio.create_task(
        deploy_service.execute_deploy_pipeline(ctx),
        name=f"builtin-agent-{deploy_id}",
    )
    deploy_service.register_deploy_task(deploy_id, task)
    logger.info(
        "内置智能体下发已提交: template=%s instance=%s auto_dispatch=%s",
        tpl.slug, inst.id, inst.auto_dispatch_enabled,
    )
    return inst, "部署中", task


async def provision_all() -> None:
    """把还没发过的平台模板全部下发。**后台任务专用**，永不抛异常。

    整条链路：确保宿主 → 等宿主能接客（分钟级，拉镜像最慢）→ 逐个 attach。
    单个模板失败只记 warning 并继续 —— 少一位内置员工，比一批全没有强。
    """
    from app.core.config import settings

    if not settings.BUILTIN_AGENTS_AUTO_DEPLOY:
        return
    if _provision_lock.locked():
        logger.debug("内置智能体下发已在进行中，跳过本次触发")
        return

    async with _provision_lock:
        try:
            await _provision_all_inner()
        except Exception as exc:  # noqa: BLE001 — 后台任务，异常只能记日志
            logger.warning("内置智能体下发失败（非致命）: %s", exc, exc_info=True)


async def _find_admin(db: AsyncSession) -> User | None:
    return (await db.execute(
        select(User)
        .where(
            (User.role == "admin") | (User.is_super_admin.is_(True)),
            not_deleted(User),
        )
        .order_by(User.created_at.asc())
        .limit(1)
    )).scalars().first()


async def _cleanup_failed_provisions(db: AsyncSession) -> int:
    """清理因部署管线失败而被软删除的内置智能体记录。

    ``_mark_provisioned`` 在实例创建后、部署管线跑完前就写入清单。如果管线失败
    且实例被软删除，slug 留在清单里会导致 ``list_pending`` 永远跳过它，内置智能体
    就彻底消失了——用户既看不到也不会被重新下发。

    这里把「管线失败 + 实例已删」的 slug 从清单里移除，让下一轮 autoheal 重新
    下发。**用户手动删除的**（最后一次 deploy_record 是 success）不移除——
    "删了不复活"只对用户主动行为生效，不对管线故障生效。

    返回被清理的 slug 数量。
    """
    from app.models.deploy_record import DeployRecord, DeployStatus
    from app.services import config_service

    done = await _provisioned_slugs(db)
    if not done:
        return 0

    to_remove: list[str] = []
    for slug in done:
        instance_slug = f"{INSTANCE_SLUG_PREFIX}{slug}"
        # 活行实例存在 → 不需要清理
        alive = (await db.execute(
            select(Instance.id).where(
                Instance.slug == instance_slug,
                not_deleted(Instance),
            ).limit(1)
        )).scalars().first()
        if alive is not None:
            continue

        # 查软删除的实例（取最新一条），看它的最后一次部署结果
        deleted_inst = (await db.execute(
            select(Instance).where(
                Instance.slug == instance_slug,
                Instance.deleted_at.is_not(None),
            ).order_by(Instance.updated_at.desc()).limit(1)
        )).scalars().first()
        if deleted_inst is None:
            # 清单有 slug 但实例根本不存在（写了清单但建行前崩了）→ 清掉
            to_remove.append(slug)
            continue

        latest_dr = (await db.execute(
            select(DeployRecord.status).where(
                DeployRecord.instance_id == deleted_inst.id,
                not_deleted(DeployRecord),
            ).order_by(DeployRecord.revision.desc()).limit(1)
        )).scalars().first()

        if latest_dr is None or latest_dr == DeployStatus.failed:
            # 部署失败 → 移除清单，让 autoheal 重新下发
            to_remove.append(slug)
        # else: latest_dr == "success" → 用户手动删除，保留（删了不复活）

    if not to_remove:
        return 0

    remaining = [s for s in done if s not in set(to_remove)]
    await config_service.set_config(
        PROVISIONED_CONFIG_KEY, json.dumps(remaining, ensure_ascii=False), db,
    )
    logger.info(
        "内置智能体清单清理：移除 %d 个失败记录 (%s)，将在本轮重新下发",
        len(to_remove), ", ".join(to_remove),
    )
    return len(to_remove)


async def _provision_all_inner() -> None:
    from app.core.deps import async_session_factory

    async with async_session_factory() as db:
        # 清理因管线失败被软删除的记录，让它们能被重新下发
        await _cleanup_failed_provisions(db)

        # 记录与容器的对齐要放在所有提前 return 之前：稳态部署（模板全发过、没有
        # 孤儿、宿主也在）下面那条 return 就走了，而「容器被换成 compose 托管的
        # 那一个」偏偏只发生在这种存量部署上。
        await reconcile_hosts(db)

        pending = await list_pending(db)
        # 宿主的存在性与「还有没有待下发模板」是**两件事**。早期这里先判 pending
        # 再 ensure_hosts，于是模板全发过之后宿主一旦没了就永远补不回来：活着的
        # 内置智能体全成孤儿，而 list_pending 是空的，自愈直接 return。
        # 只要还有内置智能体活着，宿主就必须在。
        orphans = await list_orphaned_guests(db)
        if not pending and not orphans and await list_hosts(db):
            return

        admin = await _find_admin(db)
        if admin is None:
            logger.info("内置智能体下发跳过：还没有超管账号")
            return

        # 宿主行还在但容器垮了的，先推一把重建；行没了的由 ensure_hosts 补
        await rebuild_broken_hosts(db, admin)

        hosts, note = await ensure_hosts(db, admin)
        if not hosts:
            logger.info("内置智能体下发跳过：%s", note)
            return
        if not pending and not orphans:
            return

    if await _wait_any_host_ready() is None:
        logger.warning(
            "内置智能体下发放弃：等了 %.0f 秒仍没有可接客的宿主，"
            "下次后端启动会重试", _HOST_READY_TIMEOUT_S,
        )
        return

    # ── 孤儿先归位，再发新的 ─────────────────────────────
    # 顺序有意为之：孤儿是「用户已经在用、现在坏了」的，待下发是「还没有过」的，
    # 前者的紧迫性高得多。
    try:
        healed = await reattach_orphans()
        if healed:
            logger.info("客居实例孤儿归位：%d 个已重新挂上宿主", healed)
    except Exception as exc:  # noqa: BLE001 — 归位失败不该挡住新下发
        logger.warning("客居实例孤儿归位失败: %s", exc, exc_info=True)

    # 宿主就绪可能等了很久，上面那个会话早已过期。往下每一轮都开一个短会话：
    # 同步阶段用完就还回连接池，接着在会话之外等这一位的部署管线跑完（分钟级），
    # 不占着一条连接空转。
    async with async_session_factory() as db:
        pending_slugs = [t.slug for t in await list_pending(db)]

    ok = failed = 0
    for slug in pending_slugs:
        task: asyncio.Task | None = None
        try:
            async with async_session_factory() as db:
                admin = await _find_admin(db)
                # 每轮重新挑宿主：多宿主时按客居数摊平，单宿主时顺带确认它还活着
                host = await pick_host(db)
                tpl = (await db.execute(
                    select(InstanceTemplate).where(
                        InstanceTemplate.slug == slug, not_deleted(InstanceTemplate),
                    ).limit(1)
                )).scalars().first()
                if admin is None or host is None or tpl is None:
                    logger.warning("内置智能体 %s 下发跳过：模板或宿主已不在", slug)
                    failed += 1
                    continue
                inst, note, task = await provision_one(db, admin, host, tpl)
            if inst is None:
                logger.warning("内置智能体 %s 下发跳过: %s", slug, note)
                failed += 1
                continue
            ok += 1
        except Exception as exc:  # noqa: BLE001 — 一个失败不拖垮其余
            logger.warning("内置智能体 %s 下发失败: %s", slug, exc, exc_info=True)
            failed += 1
            continue

        if task is not None:
            # 串行的理由见 provision_one 的文档字符串。管线自己会把失败写进
            # DeployRecord，这里只兜住它意外抛出来的情况。
            try:
                await task
            except Exception as exc:  # noqa: BLE001
                logger.warning("内置智能体 %s 部署管线异常: %s", slug, exc, exc_info=True)

    logger.info("内置智能体下发完成：成功 %d / 失败 %d", ok, failed)


def schedule_provision_all() -> asyncio.Task:
    """把下发挂成后台任务。首启向导用它 —— 整条链路是分钟级的，
    不能占着用户的初始化请求不放。
    """
    return asyncio.create_task(provision_all(), name="builtin-agents-provision")


async def _enforce_tool_denies_inner() -> int:
    """给已下发的内置实例补上模板声明的工具禁用集，返回改动过的实例数。

    ``apply_spec_to_instance`` 只在部署流水线末尾跑一次，模板后来加的
    ``tools.deny`` 到不了存量实例上 —— 而工具禁用集恰恰是安全边界，「新建的才
    有」等于没有。这里按模板补齐。

    **取并集，不是覆盖**：``adapter.write`` 的语义是把 deny 当完整禁用集写回，
    直接写模板那份会把用户或技能另外关掉的工具统统打开。所以先读回实例当下的
    禁用集，只往里加模板要求的那几个 —— 这条路只会关工具，永远不会开工具，
    因此可以放心地每次启动都跑。

    全程吞异常：实例离线、配置文件还没生成、引擎没接入工具管理都属常态，
    收不了口只记日志，绝不拖垮启动。
    """
    from app.core.deps import async_session_factory
    from app.services.agent_template_service import load_spec
    from app.services.nfs_mount import remote_fs
    from app.services.runtime.tool_state_adapter import tool_state_adapter_for

    changed = 0
    async with async_session_factory() as db:
        specs: dict[str, list[str]] = {}
        for inst in await list_builtin(db):
            if inst.status != InstanceStatus.running or not inst.template_slug:
                continue
            if inst.template_slug not in specs:
                tpl = (await db.execute(
                    select(InstanceTemplate).where(
                        InstanceTemplate.slug == inst.template_slug,
                        not_deleted(InstanceTemplate),
                    ).limit(1)
                )).scalars().first()
                spec = load_spec(tpl) if tpl is not None else None
                specs[inst.template_slug] = list(spec.tools.deny) if spec else []
            want = {d for d in specs[inst.template_slug] if isinstance(d, str) and d.strip()}
            if not want:
                continue

            adapter = tool_state_adapter_for(inst.runtime, inst.agent_key)
            try:
                async with remote_fs(inst, db) as fs:
                    state = await adapter.read(fs)
                    # 有清单的引擎（qwenpaw）只认清单里真有的工具：模板可能声明了
                    # 这个引擎版本还没有的名字，写进去读回来也不会出现在 deny 里，
                    # 不裁掉就成了每次启动都判「还缺」再写一遍的死循环。
                    target = (
                        want & {t.name for t in state.tools}
                        if state.tools is not None else want
                    )
                    missing = target - set(state.deny)
                    if not missing:
                        continue
                    await adapter.write(fs, sorted(set(state.deny) | target))
            except Exception as exc:  # noqa: BLE001 — 离线/配置未就绪都是常态
                logger.debug(
                    "内置智能体工具收口跳过 instance=%s：%s", inst.id, exc,
                )
                continue
            changed += 1
            logger.info(
                "内置智能体工具收口 instance=%s template=%s 新禁用=%s",
                inst.id, inst.template_slug, sorted(missing),
            )
    return changed


async def enforce_template_tool_denies() -> None:
    """:func:`_enforce_tool_denies_inner` 的永不抛异常包装。"""
    try:
        await _enforce_tool_denies_inner()
    except Exception as exc:  # noqa: BLE001 — 后台任务，异常只能记日志
        logger.warning("内置智能体工具收口失败（非致命）: %s", exc, exc_info=True)


async def _enforce_skill_denies_inner() -> int:
    """给已下发的内置实例关掉模板声明的引擎自带技能，返回改动过的实例数。

    与 :func:`_enforce_tool_denies_inner` 是同一件事的两个面：那边关工具，这边关
    技能。引擎技能池里的一份 SKILL.md 照样能把模型引到不该走的路上 ——
    ``multi_agent_collaboration`` 那份就明写「用户明确要求调用其他 agent 时优先按
    要求执行」，紧接着教它去调 ``qwenpaw agents chat``，把任务投给同宿主的其他
    agent，绕开平台的群、共享文件区与交付核查。

    **取并集，不是覆盖**：``set_disabled_skills`` 的语义是把入参当完整禁用集写回，
    直接写模板那份会把用户自己关掉的技能统统打开。所以先读回实例当下的禁用集，
    只往里加模板要求的那几个 —— 这条路只会关技能，永远不会开技能，因此可以放心
    地每次启动都跑。

    只对**已装进 workspace 的技能**有效（清单里没有的名字不会被创建出来），
    详见 ``AgentTemplateSpec.engine_skills`` 的说明。

    全程吞异常：实例离线、清单还没生成、引擎没有启停清单都属常态。
    """
    from app.core.deps import async_session_factory
    from app.services.agent_template_service import load_spec
    from app.services.nfs_mount import remote_fs
    from app.services.runtime.skill_install_adapter import skill_state_adapter_for

    changed = 0
    async with async_session_factory() as db:
        specs: dict[str, list[str]] = {}
        for inst in await list_builtin(db):
            if inst.status != InstanceStatus.running or not inst.template_slug:
                continue
            if inst.template_slug not in specs:
                tpl = (await db.execute(
                    select(InstanceTemplate).where(
                        InstanceTemplate.slug == inst.template_slug,
                        not_deleted(InstanceTemplate),
                    ).limit(1)
                )).scalars().first()
                spec = load_spec(tpl) if tpl is not None else None
                specs[inst.template_slug] = (
                    list(spec.engine_skills.deny) if spec else []
                )
            want = {
                d for d in specs[inst.template_slug]
                if isinstance(d, str) and d.strip()
            }
            if not want:
                continue

            adapter = skill_state_adapter_for(inst.runtime, inst.agent_key)
            try:
                async with remote_fs(inst, db) as fs:
                    current = set(await adapter.read_disabled_skills(fs))
                    missing = want - current
                    if not missing:
                        continue
                    # 清单里没有的技能写不进去（没装就没有条目），写完读不回来。
                    # 不比对「写了没生效」就会每次启动都判「还缺」再写一遍。
                    if not await adapter.set_disabled_skills(
                        fs, sorted(current | want),
                    ):
                        continue
                    applied = set(await adapter.read_disabled_skills(fs)) - current
                    if not applied:
                        continue
            except Exception as exc:  # noqa: BLE001 — 离线/清单未就绪都是常态
                logger.debug(
                    "内置智能体技能收口跳过 instance=%s：%s", inst.id, exc,
                )
                continue
            changed += 1
            logger.info(
                "内置智能体技能收口 instance=%s template=%s 新禁用=%s",
                inst.id, inst.template_slug, sorted(applied),
            )
    return changed


async def enforce_template_skill_denies() -> None:
    """:func:`_enforce_skill_denies_inner` 的永不抛异常包装。"""
    try:
        await _enforce_skill_denies_inner()
    except Exception as exc:  # noqa: BLE001 — 后台任务，异常只能记日志
        logger.warning("内置智能体技能收口失败（非致命）: %s", exc, exc_info=True)


async def _sync_builtin_avatars_inner() -> int:
    """给已下发的内置实例补上模板声明的头像 URL，返回改动过的实例数。

    ``apply_identity`` 只在实例创建时填空，存量实例创建时模板还没有 ``avatar_url``
    字段，于是它们永远没有头像。这里按模板补齐：只填 NULL，不覆盖用户已上传的
    自定义头像（``agent_avatar_url`` 非空就跳过）。
    """
    from app.core.deps import async_session_factory
    from app.services.agent_template_service import load_spec

    changed = 0
    async with async_session_factory() as db:
        specs: dict[str, str | None] = {}
        for inst in await list_builtin(db):
            if not inst.template_slug:
                continue
            if inst.template_slug not in specs:
                tpl = (await db.execute(
                    select(InstanceTemplate).where(
                        InstanceTemplate.slug == inst.template_slug,
                        not_deleted(InstanceTemplate),
                    ).limit(1)
                )).scalars().first()
                spec = load_spec(tpl) if tpl is not None else None
                specs[inst.template_slug] = (
                    spec.identity.avatar_url if spec else None
                )
            want = specs.get(inst.template_slug)
            if not want or inst.agent_avatar_url:
                continue
            inst.agent_avatar_url = want
            changed += 1
            logger.info(
                "内置智能体头像补齐 instance=%s template=%s avatar_url=%s",
                inst.id, inst.template_slug, want,
            )
        if changed:
            await db.commit()
    return changed


async def sync_builtin_avatars() -> None:
    """:func:`_sync_builtin_avatars_inner` 的永不抛异常包装。"""
    try:
        await _sync_builtin_avatars_inner()
    except Exception as exc:  # noqa: BLE001 — 后台任务，异常只能记日志
        logger.warning("内置智能体头像同步失败（非致命）: %s", exc, exc_info=True)


async def _redeploy_builtin_skill_files_safe() -> None:
    """容器重建后内置技能文件自愈。永不抛异常。

    QwenPaw 容器重建（升级/重启）会丢失 ``workspaces/<agent>/skills/`` 目录下的
    技能文件。``get_instance_skills`` 的 stale 清理会在用户访问时把这些记录标记为
    ``failed`` 并软删除，而 ``redeploy_builtin_skill_files`` 只查 ``installed`` +
    ``not_deleted`` 的记录，于是被清理的记录永远无法被补发 —— 形成恶性循环。

    本函数在 ``autoheal`` 中、技能禁用收口之后调用，把内置技能文件重新铺到所有
    内置智能体上。补发逻辑会同时恢复被 stale 清理误删的 ``InstanceSkill`` 记录
    （见 :func:`skill_service.redeploy_builtin_skill_files` 的前置恢复逻辑）。

    **时序保证**：autoheal 在后端启动时跑，先补文件，之后用户访问时
    ``scan_skills`` 就能找到文件，stale 清理不会触发。
    """
    from app.core.deps import async_session_factory
    from app.services.skill_service import redeploy_builtin_skill_files

    try:
        async with async_session_factory() as db:
            builtins = await list_builtin(db)
            if not builtins:
                return
            instance_ids = [inst.id for inst in builtins]
            result = await redeploy_builtin_skill_files(
                db, instance_ids=instance_ids, dry_run=False,
            )
        logger.info(
            "内置技能文件自愈完成：补发 %d，跳过 %d，失败 %d",
            len(result.get("redeployed", [])),
            len(result.get("skipped", [])),
            len(result.get("failed", [])),
        )
    except Exception as exc:  # noqa: BLE001 — 后台任务，异常只能记日志
        logger.warning("内置技能文件自愈失败（非致命）: %s", exc, exc_info=True)


async def _heal_host_llm_config_safe() -> None:
    """宿主容器换掉或数据目录重建后，provider 凭证自愈。永不抛异常。

    供应商凭证是**容器级**的（``.qwenpaw/.secret/providers``），客居实例一律不写
    （见 :func:`llm_config_service._write_qwenpaw_runtime_config`），整个宿主里所有
    内置智能体共用宿主那一份。而宿主那一份只在 :func:`_claim_host` **首次认领**时
    写过一次——存量部署后来把宿主换成 compose 托管的那个容器（数据目录跟着换或被
    重建）走的是 :func:`_sync_host_facts`，它只对齐端口和版本，不补凭证。

    结果是宿主没有任何 provider，引擎每建一次 agent 就抛 ``No active model
    configured``，经渠道基类改写成 ``Internal error`` 回到平台。用户侧两种表现：
    单聊内置智能体每轮都「运行失败：Internal error」；走统一工作入口时分派者把活
    交给通用助手、通用助手立刻报错，分派者退回自己直接答——于是「能回话，但不会
    搜索、也没有思考过程」。两者是同一个原因。

    只在**探到确实缺失**时才重下发：下发末尾会重启宿主容器，把整个宿主的内置智能
    体都晃一下，不该每次启动都来一遍。

    补完立刻生效：下发侧写完盘会再经引擎自己的 ``/api/models`` 把同一份配置推进正在
    跑的进程（``ProviderManager`` 是进程级单例，只写文件要等冷启动）。热下发失败才
    回落到重启，而按服务对待的宿主后端不重启它——那种情况下发侧会打一条 ERROR 说明
    该执行哪条命令（见 :func:`llm_config_service._write_qwenpaw_runtime_config`），
    本函数不重复告警。
    """
    from app.core.deps import async_session_factory
    from app.services.llm_config_service import (
        qwenpaw_llm_config_present,
        sync_runtime_llm_config,
    )

    try:
        async with async_session_factory() as db:
            for host in await list_hosts(db):
                if host.status != InstanceStatus.running:
                    continue
                try:
                    if await qwenpaw_llm_config_present(host, db):
                        continue
                    logger.warning(
                        "共享宿主 %s 的 provider 凭证缺失，重新下发 LLM 配置", host.slug,
                    )
                    await sync_runtime_llm_config(host, db)
                    await db.commit()
                    logger.info("共享宿主 %s 的 provider 配置已重新写入", host.slug)
                except Exception as exc:  # noqa: BLE001 — 单个宿主失败不拖垮其余
                    logger.warning(
                        "共享宿主 %s 的 LLM 配置自愈失败（非致命）: %s",
                        host.slug, exc, exc_info=True,
                    )
    except Exception as exc:  # noqa: BLE001 — 后台任务，异常只能记日志
        logger.warning("共享宿主 LLM 配置自愈失败（非致命）: %s", exc, exc_info=True)


async def autoheal() -> None:
    """补齐缺失的内置智能体。后端启动时跑一次。

    存量部署的初始化标志早已置上，不补一次就永远没有内置员工；新增模板也靠这条
    路补发。整段永不抛异常：补种是增强，不能拖垮启动。

    下发之后再按模板收一次工具与技能的口子：模板的 ``tools.deny`` /
    ``engine_skills.deny`` 只在部署末尾落一次，存量实例要靠这条路才等得到
    （见 :func:`enforce_template_tool_denies`、:func:`enforce_template_skill_denies`）。

    补完实例先看一眼宿主的 provider 凭证还在不在：不在就整个宿主的内置智能体都没
    模型可用，后面收工具口子、补技能文件全是白做（见
    :func:`_heal_host_llm_config_safe`）。它可能重启宿主容器，所以排在依赖容器在线
    的那几步**之前**。

    最后补发一次内置技能文件：容器重建后技能文件会丢失，这里把磁盘上的权威副本
    重新铺到所有内置智能体上（见 :func:`_redeploy_builtin_skill_files_safe`）。
    """
    await provision_all()
    await _heal_host_llm_config_safe()
    await enforce_template_tool_denies()
    await enforce_template_skill_denies()
    await _redeploy_builtin_skill_files_safe()
    await sync_builtin_avatars()
