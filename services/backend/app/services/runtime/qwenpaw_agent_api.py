"""调用 QwenPaw 容器里的管理 API（agent 生命周期 + LLM provider）。

两类调用共用一套传输，所以收在同一个模块里：**引擎的权威状态活在容器进程的内存
里，平台改不了，只能调它的 HTTP API。**

- **agent 生命周期**：共享宿主模式下，「新增一个客居实例」等价于「在宿主容器里新
  建一个 agent 并把它拉起来」，这套能力只在 ``MultiAgentManager`` 里有；
- **LLM provider**：``ProviderManager`` 是**进程级单例**，凭证只在第一次
  ``get_instance()`` 时从 ``{SECRET_DIR}/providers`` 读一遍，之后没有任何 watcher
  会重读（``provider_manager.py`` 的 ``load_active_model`` / ``custom_path.glob``）。
  平台从卷外写文件只对**下一次冷启动**有效；要让当前进程立刻用上新凭证，只能走
  ``/api/models`` 这套接口（见 :func:`apply_providers`）。

**两条传输，一套语义。** 请求内容完全一样，区别只在怎么把它送到引擎网关：

- **直连**（``settings.SHARED_HOST_URL`` 覆盖到该宿主时）：后端与 compose 托管的
  宿主同在一个 compose 网络里，服务名就是 DNS，直接 ``http://shared-host:8088``。
  这是把共享宿主**当普通服务**而不是「后端建的那个容器」来对待——不依赖容器名、
  不需要 docker.sock，宿主重命名、重建、换 compose 项目名都不影响。
- **exec**（默认，也是 K8s 与后端自建独占容器唯一的路）：``docker exec`` /
  ``kubectl exec`` 进容器，再打环回口 ``127.0.0.1:8088``。它对编排形态一视同仁，
  不关心端口有没有映射、后端跟容器在不在同一网段，代价是必须知道容器名 / Pod 名。

两条路对引擎是同一个请求。唯一的行为差异在鉴权：QwenPaw 的 ``AuthMiddleware``
只在「启用了鉴权且注册过控制台用户」时才拦 ``/api/``，它自己的 CLI
（``qwenpaw agents delete``）就是直连 ``http://127.0.0.1:8088`` 且不带任何 token。
真开了鉴权，直连会拿到 401/403（错误信息会点明这一点），把 ``SHARED_HOST_URL``
留空退回 exec 即可。

**为什么不直接改配置文件**：
``config.json`` 的 ``agents.profiles`` 是容器进程也在写的（保存设置、启停 agent
都会整份回写），平台从外面改就是典型的丢更新。更要命的是新建 agent 之后没有任何
东西会去启动它：``AgentConfigWatcher`` 是 per-agent 的，新 agent 根本没有 watcher；
``reload_agent`` 对没跑起来的 agent 直接返回 False。唯一能把新 agent 拉起来的入口
是 ``PATCH /api/agents/{id}/toggle``（内部走 ``manager.get_agent``）。

例外是 ``write_tunnel_channel``：它写的是 per-agent 的 ``agent.json``，且只在 agent
尚未启动时调用，此刻容器内没有任何东西会碰这个文件，直接写反而比拼一个完整的
``AgentProfileConfig`` 请求体更稳。
"""

from __future__ import annotations

import base64
import json
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.nfs_mount import RemoteFS

logger = logging.getLogger(__name__)

# 容器内环回口。QwenPaw 的 CLI 用的也是这个默认值。
LOCAL_HOST = "127.0.0.1"
DEFAULT_PORT = 8088

# agent 生命周期调用的默认预算：建 agent 会铺工具链和工作区，冷启动能到几十秒，
# 给短了会在部署管线里随机失败。
_HTTP_TIMEOUT_S = 120.0
# provider 下发只是改几条内存记录 + 写小文件，正常是毫秒级。它是**优化路径**——
# 失败就回落到写盘 + 重启，结果一样——所以宁可早点放弃：部署管线里容器可能刚起来
# 端口通了但服务没就绪，拿 120s 去等一个反正要回落的调用是纯浪费。
_PROVIDER_TIMEOUT_S = 20.0

# 单行 Python，靠 argv 传参、body 走 base64 —— 全程不出现双引号和换行，
# 免得在 docker exec / kubectl exec 的命令行拼接里被转义规则咬到。
# 用 http.client 而非 urllib：前者对 4xx/5xx 不抛异常，省掉一个 try/except，
# 而 try 语句没法塞进用 `;` 连接的单行程序里。
_HTTP_ONELINER = (
    "import base64,json,sys,http.client;"
    "a=sys.argv;"
    "b=base64.b64decode(a[5]) if a[5] else None;"
    "c=http.client.HTTPConnection(a[2],int(a[3]),timeout=float(a[6]));"
    "c.request(a[1],a[4],body=b,headers={'Content-Type':'application/json'});"
    "r=c.getresponse();"
    "print(json.dumps({'status':r.status,'body':r.read().decode('utf-8','replace')}))"
)


class QwenPawAgentApiError(RuntimeError):
    """宿主容器里的 agent 管理调用失败。"""

    def __init__(self, message: str, *, status: int = 0, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body


def _base_url_for(fs: RemoteFS) -> str:
    """这次请求该直连哪个地址，空串表示走 exec。

    判断依据是 ``fs`` 最终落到哪个宿主上：客居实例的 ``remote_fs`` 已经解析过载体，
    ``DockerFS.slug`` 拿到的就是**宿主**的 slug。``PodFS`` 没有这个属性（K8s 形态
    没有 compose，宿主仍由后端创建），永远走 exec。

    地址本身由 ``shared_host`` 解析——「哪些宿主按普通服务对待」是部署形态的判断，
    不是 agent 管理这一层的判断，健康探测、认领、记录核对读的是同一份声明。
    """
    from app.services import shared_host

    return shared_host.gateway_url_for(getattr(fs, "slug", ""))


def _parse_body(body: str) -> Any:
    if not body:
        return None
    try:
        return json.loads(body)
    except ValueError:
        return body


async def _request(
    fs: RemoteFS,
    method: str,
    path: str,
    payload: dict | None = None,
    *,
    port: int = DEFAULT_PORT,
    python_bin: str = "python3",
    timeout: float = _HTTP_TIMEOUT_S,
) -> Any:
    """发一个管理请求，返回解析后的响应体。

    直连可用就直连，否则进容器打环回口。``port`` 只对 exec 那条路有意义——直连的
    端口已经写在配置的 URL 里。``timeout`` 两条路都生效，口径必须一致：同一个调用
    在直连时等 20s、在 exec 时等 120s，会让「超时了没有」变成看部署形态的抽签。
    """
    base_url = _base_url_for(fs)
    if base_url:
        return await _request_http(base_url, method, path, payload, timeout)
    return await _request_exec(
        fs, method, path, payload,
        port=port, python_bin=python_bin, timeout=timeout,
    )


async def _request_http(
    base_url: str,
    method: str,
    path: str,
    payload: dict | None,
    timeout: float = _HTTP_TIMEOUT_S,
) -> Any:
    """直连引擎网关。后端与 compose 托管的宿主同在一个 compose 网络。"""
    import httpx

    url = f"{base_url}{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.request(method, url, json=payload)
    except httpx.HTTPError as e:
        raise QwenPawAgentApiError(
            f"宿主网关 {method} {url} 请求失败: {e}。"
            f"确认 SHARED_HOST_URL 指向的服务已启动且与后端同网络",
        ) from e

    body = resp.text
    if resp.status_code >= 400:
        hint = ""
        if resp.status_code in (401, 403):
            hint = (
                "。宿主控制台启用了鉴权，直连需要凭证——"
                "把 SHARED_HOST_URL 留空可退回 docker exec 的环回口调用"
            )
        raise QwenPawAgentApiError(
            f"宿主网关 {method} {path} 返回 {resp.status_code}{hint}: {body[:300]}",
            status=resp.status_code,
            body=body,
        )
    return _parse_body(body)


async def _request_exec(
    fs: RemoteFS,
    method: str,
    path: str,
    payload: dict | None = None,
    *,
    port: int = DEFAULT_PORT,
    python_bin: str = "python3",
    timeout: float = _HTTP_TIMEOUT_S,
) -> Any:
    """在容器里发一个本地 HTTP 请求，返回解析后的响应体。"""
    body_b64 = ""
    if payload is not None:
        body_b64 = base64.b64encode(
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        ).decode("ascii")

    raw = await fs.exec_command([
        python_bin, "-c", _HTTP_ONELINER,
        method, LOCAL_HOST, str(port), path, body_b64, str(timeout),
    ])

    # exec_command 在 k8s 侧会把 stderr 并进 stdout，容器里的告警可能混在前面，
    # 只认最后一行 JSON。
    line = next(
        (ln for ln in reversed((raw or "").strip().splitlines()) if ln.strip()),
        "",
    )
    try:
        envelope = json.loads(line)
        status = int(envelope["status"])
        body = envelope["body"]
    except (ValueError, KeyError, TypeError) as e:
        raise QwenPawAgentApiError(
            f"宿主容器内 {method} {path} 无法解析响应: {(raw or '')[:500]}",
        ) from e

    if status >= 400:
        raise QwenPawAgentApiError(
            f"宿主容器内 {method} {path} 返回 {status}: {body[:300]}",
            status=status,
            body=body,
        )

    return _parse_body(body)


async def request_engine_api(
    fs: RemoteFS, method: str, path: str, payload: dict | None = None, **kwargs,
) -> Any:
    """``_request`` 的公开名，给别的引擎用。

    传输层与引擎无关——它做的只是「直连宿主网关 / 进容器打环回口」这两条路的选择，
    换个 ``port`` 与 ``python_bin`` 就能打别的引擎。模块名带 qwenpaw 是历史（这里
    最早只有 agent 管理调用），别被名字骗了以为它只服务 qwenpaw。

    写成转调而不是 ``request_engine_api = _request``：别名在 import 时就把函数对象
    绑死了，测试 monkeypatch ``_request`` 对它不生效，而这个模块的既有测试正是这么
    打桩的（``tests/test_qwenpaw_provider_api.py``）。
    """
    return await _request(fs, method, path, payload, **kwargs)


async def list_agent_ids(fs: RemoteFS, *, port: int = DEFAULT_PORT) -> list[str]:
    """宿主容器里当前配置的 agent id 列表。"""
    data = await _request(fs, "GET", "/api/agents", port=port)
    agents = (data or {}).get("agents") if isinstance(data, dict) else None
    if not isinstance(agents, list):
        return []
    return [a.get("id", "") for a in agents if isinstance(a, dict) and a.get("id")]


async def list_slash_commands(
    fs: RemoteFS, agent_key: str, *, port: int = DEFAULT_PORT,
) -> list[dict]:
    """这个 agent 当前注册的斜杠命令。

    QwenPaw 自己就把清单当成「给前端填命令菜单」用的（``routers/workspace.py``
    的 ``get_available_commands``），内容是 workspace 注册表的实时快照：内置会话
    命令、control 命令、以及插件 / mode 在 bootstrap 时动态注册的那些。技能不在
    这份清单里——它们走的是注册表的 ``fallback``（``/<技能名>`` 直接读 SKILL.md），
    平台侧另有 ``GET /instances/{id}/skills`` 那条通路可列。
    """
    data = await _request(
        fs, "GET",
        f"/api/agents/{agent_key}/workspace/commands/available",
        port=port,
    )
    raw = (data or {}).get("commands") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").lstrip("/")
        if not name:
            continue
        out.append({
            "name": name,
            "description": str(item.get("description") or ""),
            "category": str(item.get("category") or ""),
        })
    return out


async def create_agent(
    fs: RemoteFS,
    agent_key: str,
    name: str,
    description: str = "",
    *,
    port: int = DEFAULT_PORT,
) -> None:
    """在宿主容器里新建一个 agent（建工作区 + 写配置，但**不启动**）。

    ``skill_names`` 一律传空：技能由平台的技能安装流程下发，交给 QwenPaw 的技能池
    会绕开平台的安装记录，两边对不上账。
    """
    await _request(
        fs, "POST", "/api/agents",
        {
            "id": agent_key,
            "name": name,
            "description": description or "",
            "skill_names": [],
        },
        port=port,
    )
    logger.info("宿主容器已创建 agent: %s (name=%s)", agent_key, name)


async def set_agent_enabled(
    fs: RemoteFS,
    agent_key: str,
    enabled: bool,
    *,
    port: int = DEFAULT_PORT,
) -> None:
    """启用 / 停用 agent。

    这是**唯一**能把一个没跑起来的 agent 拉起来的入口（内部走
    ``manager.get_agent``）；``PUT /api/agents/{id}`` 触发的 ``reload_agent``
    对未启动的 agent 只会返回 False。
    """
    await _request(
        fs, "PATCH", f"/api/agents/{agent_key}/toggle",
        {"enabled": bool(enabled)},
        port=port,
    )
    logger.info("宿主容器 agent %s enabled=%s", agent_key, enabled)


async def reload_agent(
    fs: RemoteFS, agent_key: str, *, port: int = DEFAULT_PORT,
) -> None:
    """重载 agent 配置，让桥接进程重读 ``agent.json``。

    ``PATCH /toggle`` 启动 agent 时引擎可能重新初始化工作区并覆盖
    ``agent.json``，导致此前 ``write_tunnel_channel`` 写入的 ``staffos``
    隧道身份丢失。在 toggle **之后**重新写入隧道配置，再调本函数 reload，
    桥接进程就会重读 ``agent.json`` 并用新的 ``instance_id`` / ``token``
    连接隧道。
    """
    await _request(fs, "PUT", f"/api/agents/{agent_key}", {}, port=port)
    logger.info("宿主容器 agent %s 配置已重载", agent_key)


async def delete_agent(
    fs: RemoteFS, agent_key: str, *, port: int = DEFAULT_PORT,
) -> None:
    """停掉并移除 agent。QwenPaw 不会删工作区目录，由调用方决定是否清理。"""
    await _request(fs, "DELETE", f"/api/agents/{agent_key}", port=port)
    logger.info("宿主容器已删除 agent: %s", agent_key)


async def write_tunnel_channel(
    fs: RemoteFS,
    agent_key: str,
    *,
    instance_id: str,
    token: str,
    api_url: str,
    tunnel_url: str = "",
) -> None:
    """把本实例的隧道身份写进该 agent 的 ``agent.json``。

    必须显式写 per-agent 的 ``instance_id`` / ``token``：桥接插件在配置缺这两项时
    会回落到容器级的 ``STAFFOS_INSTANCE_ID`` / ``STAFFOS_TOKEN`` 环境变量，
    于是同一容器里的多个 agent 会用**同一个** instance_id 去连隧道，后连上的把先
    连上的顶掉（服务端按 instance_id 唯一化连接，同 id 重连直接 4010 kick）。
    表现是若干个员工轮流掉线，日志上却看不出任何错误。
    """
    from app.services.runtime.registries.runtime_registry import (
        agent_workspace_rel_for,
    )

    config_rel = f"{agent_workspace_rel_for('qwenpaw', agent_key)}/agent.json"
    raw = await fs.read_text(config_rel)
    if raw is None:
        raise QwenPawAgentApiError(f"agent 配置不存在: {config_rel}")
    try:
        config = json.loads(raw)
    except ValueError as e:
        raise QwenPawAgentApiError(f"agent 配置无法解析: {config_rel}") from e
    if not isinstance(config, dict):
        raise QwenPawAgentApiError(f"agent 配置不是对象: {config_rel}")

    channels = config.get("channels")
    if not isinstance(channels, dict):
        channels = {}
    entry = channels.get("staffos")
    entry = dict(entry) if isinstance(entry, dict) else {}
    entry.update({
        "enabled": True,
        "instance_id": instance_id,
        "token": token,
        "api_url": api_url,
        "tunnel_url": tunnel_url or "",
    })
    channels["staffos"] = entry
    config["channels"] = channels

    await fs.write_text(
        config_rel, json.dumps(config, indent=2, ensure_ascii=False),
    )
    logger.info("已写入 agent %s 的隧道身份 (instance_id=%s)", agent_key, instance_id)


# ── LLM provider ────────────────────────────────────────────
#
# 路由前缀是 ``/api/models`` 而不是 ``/api/providers``：QwenPaw 的
# ``routers/providers.py`` 用的是 ``APIRouter(prefix="/models")``，聚合时再套
# ``/api``。文件名和路径对不上是引擎侧的历史包袱，这里以实际路径为准。
_PROVIDERS_API = "/api/models"


async def list_providers(
    fs: RemoteFS, *, port: int = DEFAULT_PORT,
) -> dict[str, set[str]]:
    """容器里已登记的 provider：``{provider_id: {model_id, ...}}``。

    调用方必须先问一遍再决定「建还是改」：``add_custom_provider`` 撞到同名 id
    **不会报错**，而是靠 ``_resolve_custom_provider_id`` 悄悄改名成
    ``<id>-new`` 再建一条。重复 POST 的后果不是幂等，是每同步一次多出一个
    僵尸 provider，且平台的托管清单认不出它们。
    """
    data = await _request(
        fs, "GET", _PROVIDERS_API, port=port, timeout=_PROVIDER_TIMEOUT_S,
    )
    if not isinstance(data, list):
        return {}
    result: dict[str, set[str]] = {}
    for item in data:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        models = set()
        for key in ("models", "extra_models"):
            for m in item.get(key) or []:
                if isinstance(m, dict) and m.get("id"):
                    models.add(str(m["id"]))
        result[str(item["id"])] = models
    return result


async def apply_providers(
    fs: RemoteFS,
    providers: list[dict],
    active: dict | None,
    *,
    stale_ids: list[str] | None = None,
    port: int = DEFAULT_PORT,
) -> None:
    """把一批 provider 与 active model 推进**正在跑的**引擎进程。

    ``providers`` / ``active`` 就是 ``_build_qwenpaw_provider_payload`` 产出的那两
    份，与写盘用的是同一个来源——两条路只是同一份意图的两种落地方式，不能各算各的。

    引擎侧的落地顺序是有讲究的：

    1. ``POST /custom-providers`` **只对不存在的 id** 发（原因见
       :func:`list_providers`），且这个接口不收 ``api_key``；
    2. ``PUT /{id}/config`` 才把 ``api_key`` / ``base_url`` 写进去，已存在的 provider
       也走这一步——凭证轮换、LLM Proxy 地址变更都靠它；
    3. 缺的 model 逐个 ``POST /{id}/models``。已存在的不能重发：引擎的
       ``add_model`` 撞重复返回失败，接口直接 404；
    4. 最后 ``PUT /active`` ``scope=global``。它内部会校验 provider 与 model 都存在，
       所以必须排在前三步之后；成功即同时更新单例内存与 ``active_model.json``。

    ``stale_ids`` 是上一轮托管清单里、这轮不再需要的 provider——不删掉的话，引擎内存
    里仍留着指向已下线供应商的凭证。

    失败一律抛 :class:`QwenPawAgentApiError`，由调用方决定回落（通常是重启容器）。
    """
    existing = await list_providers(fs, port=port)

    for provider in providers:
        provider_id = str(provider.get("id") or "")
        if not provider_id:
            continue
        wanted_models = [
            m for m in (provider.get("models") or [])
            if isinstance(m, dict) and m.get("id")
        ]
        if provider_id not in existing:
            await _request(
                fs, "POST", f"{_PROVIDERS_API}/custom-providers",
                {
                    "id": provider_id,
                    "name": provider.get("name") or provider_id,
                    "default_base_url": provider.get("base_url") or "",
                    "chat_model": provider.get("chat_model") or "OpenAIChatModel",
                    "models": [
                        {"id": str(m["id"]), "name": str(m.get("name") or m["id"])}
                        for m in wanted_models
                    ],
                },
                port=port, timeout=_PROVIDER_TIMEOUT_S,
            )
            existing[provider_id] = {str(m["id"]) for m in wanted_models}
            logger.info("宿主容器已创建 provider: %s", provider_id)

        # 平台托管的 provider（staffos-*）没人在引擎侧调 generate_kwargs，
        # 这个请求体里它固定为空 dict，不会覆盖掉谁的手工配置。
        await _request(
            fs, "PUT", f"{_PROVIDERS_API}/{provider_id}/config",
            {
                "api_key": provider.get("api_key") or "",
                "base_url": provider.get("base_url") or "",
                "chat_model": provider.get("chat_model") or "OpenAIChatModel",
            },
            port=port, timeout=_PROVIDER_TIMEOUT_S,
        )

        for model in wanted_models:
            model_id = str(model["id"])
            if model_id in existing.get(provider_id, set()):
                continue
            await _request(
                fs, "POST", f"{_PROVIDERS_API}/{provider_id}/models",
                {"id": model_id, "name": str(model.get("name") or model_id)},
                port=port, timeout=_PROVIDER_TIMEOUT_S,
            )
            existing.setdefault(provider_id, set()).add(model_id)

    for stale_id in stale_ids or []:
        if stale_id not in existing:
            continue
        try:
            await _request(
                fs, "DELETE", f"{_PROVIDERS_API}/custom-providers/{stale_id}",
                port=port, timeout=_PROVIDER_TIMEOUT_S,
            )
            logger.info("宿主容器已移除下线的 provider: %s", stale_id)
        except QwenPawAgentApiError as e:
            # 清不掉旧的不该拖垮新的下发：留一条陈旧 provider 只是多一条选项，
            # 而中断在这里会让新凭证根本没机会生效。
            logger.warning("宿主容器移除 provider %s 失败: %s", stale_id, e)

    if active and active.get("provider_id") and active.get("model"):
        await _request(
            fs, "PUT", f"{_PROVIDERS_API}/active",
            {
                "provider_id": str(active["provider_id"]),
                "model": str(active["model"]),
                "scope": "global",
            },
            port=port, timeout=_PROVIDER_TIMEOUT_S,
        )
        logger.info(
            "宿主容器 active model 已切到 %s/%s",
            active["provider_id"], active["model"],
        )


def gateway_port_for(runtime: str) -> int:
    """引擎在容器内监听的端口。"""
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY

    spec = RUNTIME_REGISTRY.get(runtime)
    return spec.gateway_port if spec else DEFAULT_PORT
