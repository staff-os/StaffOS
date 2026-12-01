"""把共享宿主当作**一个普通服务**来看的那一层。

宿主原本是后端在运行时创建的容器，所以后端理所当然地拿 docker CLI 管它：
``inspect`` 探状态、``restart`` 重启、``rm`` 销毁、``exec`` 打进去干活。它升格成
``docker-compose.yml`` 里一个独立服务之后，这套动作全部越权了——服务的生命周期归
编排（``restart: unless-stopped``、``docker compose up -d``），后端只该像对待
postgres、llm-proxy 那样对待它：**知道它的地址，探它活着没有，通过它的 API 干活**。

本模块就是那个「地址 + 探活」。判据只有一条：**配了 ``SHARED_HOST_URL`` 就当服务**。
没配的（K8s、存量部署没更新 compose、后端自建的容器）一律走原来的 docker 那条路，
行为不变。

配置解析的规则见 ``settings.SHARED_HOST_URL`` 的注释。这里额外说明为什么判据不是
「读容器的 ``com.docker.compose.service`` 标签」（P3 的做法）：那个判据要求后端能按
容器名找到它，而「不再需要容器名」正是这一步要拿到的结果。改成读部署方的声明，判据
本身就不再依赖 docker。
"""

from __future__ import annotations

import functools
import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

# 引擎自报版本长这样：{"version": "2.0.1"}。镜像 tag 的写法带 v 前缀（v2.0.1），
# 两处要写进同一列，统一补齐，免得管理页上同一个宿主一会儿显示 2.0.1 一会儿 v2.0.1。
_VERSION_PATH = "/api/version"


@functools.lru_cache(maxsize=1)
def _gateway_urls() -> dict[str, str]:
    """宿主 slug → 服务地址。空表示没有任何宿主按服务对待。

    ``SHARED_HOST_URL`` 支持两种写法。单 URL 只在 ``BUILTIN_AGENTS_HOST_COUNT == 1``
    时生效：多宿主下没法判断它指哪一个，猜错就是请求打到了错误的容器——那种错很难
    发现（实例看着一切正常，只是永远连不上隧道），宁可整体回落到 docker 并留 warning。

    结果缓存：配置在进程生命周期内不变，而这些函数在每轮健康巡检里都会调。
    """
    from app.core.config import settings

    raw = (settings.SHARED_HOST_URL or "").strip()
    if not raw:
        return {}

    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except ValueError:
            logger.warning("SHARED_HOST_URL 不是合法 JSON，共享宿主回落到 docker: %r", raw[:200])
            return {}
        if not isinstance(parsed, dict):
            logger.warning("SHARED_HOST_URL 的 JSON 不是对象，共享宿主回落到 docker")
            return {}
        return {
            str(k): str(v).rstrip("/")
            for k, v in parsed.items()
            if isinstance(k, str) and isinstance(v, str) and v.strip()
        }

    if not raw.startswith(("http://", "https://")):
        logger.warning(
            "SHARED_HOST_URL=%r 既不是 JSON 也不是 http(s) 地址，共享宿主回落到 docker",
            raw[:200],
        )
        return {}

    count = max(1, settings.BUILTIN_AGENTS_HOST_COUNT)
    if count != 1:
        logger.warning(
            "SHARED_HOST_URL 是单个地址，但 BUILTIN_AGENTS_HOST_COUNT=%d —— "
            "无法判断它指哪个宿主，共享宿主回落到 docker。"
            "多宿主请改用 JSON 写法：{\"builtin-host-1\":\"...\"}",
            count,
        )
        return {}

    from app.services.builtin_agents import HOST_SLUG_PREFIX

    return {f"{HOST_SLUG_PREFIX}1": raw.rstrip("/")}


def gateway_url_for(slug: str) -> str:
    """这个宿主的服务地址，空串表示它不按服务对待。"""
    return _gateway_urls().get(slug, "") if slug else ""


def is_service_managed(slug: str) -> bool:
    """这个宿主是不是「一个普通服务」——是的话后端不碰它的容器。

    对应的处置：状态看 HTTP 探活而不是 ``docker inspect``；重启 / 销毁 / 重建一律
    不受理（那是 ``docker compose`` 的事）；管 agent 直连服务地址。
    """
    return bool(gateway_url_for(slug))


def published_port() -> str:
    """宿主发布到宿主机上的端口（``SHARED_HOST_PORT``）。

    两处要用，都跟「探活」无关：拼 ``ingress_domain`` 给人看，以及写进
    ``env_vars.DOCKER_HOST_PORT`` 让新建独占实例的端口分配避开它。

    以前这个值是 ``docker inspect`` 出来的。改读部署方的声明，是因为 compose 里本来
    就写着 ``${SHARED_HOST_PORT:-4519}:8088`` —— 端口是**部署时决定**的，向 docker
    反问一遍并没有让它更准，只是多了一条对容器名的依赖。
    """
    from app.core.config import settings

    return str(settings.SHARED_HOST_PORT or "").strip()


def _normalize_version(raw: str) -> str:
    """引擎自报 ``2.0.1``，镜像 tag 写作 ``v2.0.1``，统一成后者。"""
    v = (raw or "").strip()
    if not v:
        return ""
    return v if v.startswith("v") else f"v{v}"


async def probe_facts(slug: str) -> dict[str, Any] | None:
    """宿主服务的当前事实，取不到返回 ``None``。

    返回结构与 ``inspect_container`` 的消费方对齐，但字段来源全换了：

    - ``running``：探得通 = 在跑。服务活着的定义就是它响应请求，比容器 ``State.Running``
      更接近调用方真正关心的东西（容器在跑但引擎卡死时，inspect 会说一切正常）；
    - ``image_version``：引擎自报，比镜像 tag 更是真相；
    - ``host_port``：读部署声明。

    ``None`` 只在「这个宿主压根不按服务对待」时返回，调用方据此回落到 docker 那条路。
    探不通返回的是 ``running=False``，不是 ``None`` —— 两者的处置不同。
    """
    import httpx

    base = gateway_url_for(slug)
    if not base:
        return None

    facts: dict[str, Any] = {
        "running": False,
        "image_version": "",
        "host_port": published_port(),
    }
    try:
        async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
            resp = await client.get(f"{base}{_VERSION_PATH}")
    except httpx.HTTPError as e:
        logger.info("共享宿主 %s 探活失败（%s）: %s", slug, base, e)
        return facts

    if resp.status_code >= 400:
        # 有人应答就说明服务在，只是这个接口不给看（例如启用了鉴权）。
        # 版本读不到就空着，不该因此把一台活着的宿主判成挂了。
        logger.info("共享宿主 %s 的 %s 返回 %d，按在跑处理", slug, _VERSION_PATH, resp.status_code)
        facts["running"] = True
        return facts

    facts["running"] = True
    try:
        data = resp.json()
    except ValueError:
        return facts
    if isinstance(data, dict):
        facts["image_version"] = _normalize_version(str(data.get("version") or ""))
    return facts


async def probe_alive(slug: str, runtime: str) -> dict[str, Any]:
    """健康探测，返回 ``http_probe`` 的结构（``healthy`` / ``detail``）。

    与探普通实例走的是同一个 ``http_probe``，只是地址来自服务声明而不是
    ``ingress_domain``（那个是发布到宿主机上的地址，后端在容器里未必够得着）。
    """
    from app.services.runtime.compute.base import http_probe
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY

    base = gateway_url_for(slug)
    if not base:
        return {"healthy": None, "detail": "not service-managed"}

    rt_spec = RUNTIME_REGISTRY.get(runtime)
    probe_path = rt_spec.health_probe_path if rt_spec else _VERSION_PATH
    if probe_path is None:
        return {"healthy": True, "detail": "no http probe configured"}
    return await http_probe(base, path=probe_path)
