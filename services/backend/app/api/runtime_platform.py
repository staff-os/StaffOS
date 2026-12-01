"""运行时平台自省端点 —— 把几张进程内注册表读出来。

这些注册表（引擎、计算提供程序、传输、上下文桥接、渠道、钩子、中间件管道）
本来只有代码读得到。托管环境要让人回答「这台平台支持哪些算力、哪些引擎」，
自省接口是那个问题的下半句——环境声明 ``compute.provider: docker`` 之前，
得先能看到 docker 确实注册了。

**只读、无副作用**，返回的都是注册时写死的声明，不查库、不碰集群。

一个刻意的缺席：前端此前预留的 ``node-types`` 没有实现，因为后端**没有**
节点类型注册表。造一张假的比没有更糟——页面会显示一份没人维护、也没人
按它工作的清单。相应的前端区块一并移除。
"""

from fastapi import APIRouter, Depends

from app.core.security import get_current_user
from app.models.user import User
from app.schemas.common import ApiResponse

router = APIRouter()


@router.get("/runtimes", response_model=ApiResponse[list[dict]])
async def list_runtimes(_user: User = Depends(get_current_user)):
    """已注册的工作引擎及其声明式能力位。"""
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY

    specs = sorted(RUNTIME_REGISTRY.all_runtimes(), key=lambda s: (s.order, s.runtime_id))
    return ApiResponse(data=[
        {
            "runtime_id": s.runtime_id,
            "description": s.description or "",
            "display_name": s.display_name or s.runtime_id,
            "display_description": s.display_description,
            "display_tags": list(s.display_tags),
            "display_powered_by": s.display_powered_by or None,
            "order": s.order,
            "image_registry_key": s.image_registry_key,
            "available": s.available,
            "gateway_port": s.gateway_port,
            # 能力位。接新引擎时这张表就是清单：每一项都要显式表态。
            "capabilities": {
                "channel_plugins": s.supports_channel_plugins,
                "native_memory": s.has_native_memory,
                "canvas": s.has_canvas,
                "web_ui": s.has_web_ui,
                "userns_sandbox": s.needs_userns_sandbox,
                "inherits_org_providers": s.inherits_org_providers,
                "requires_companion": s.requires_companion,
            },
        }
        for s in specs
    ])


@router.get("/compute-providers", response_model=ApiResponse[list[dict]])
async def list_compute_providers(_user: User = Depends(get_current_user)):
    """已注册的计算提供程序。托管环境的 ``compute.provider`` 取值就来自这里。"""
    from app.services.runtime.registries.compute_registry import COMPUTE_REGISTRY

    return ApiResponse(data=[
        {
            "compute_id": spec.compute_id,
            "description": spec.description or "",
            "supports_sidecar": spec.supports_sidecar,
            "capabilities": sorted(spec.capabilities),
        }
        for spec in sorted(COMPUTE_REGISTRY.all_providers(), key=lambda s: s.compute_id)
    ])


@router.get("/transport-adapters", response_model=ApiResponse[list[dict]])
async def list_transport_adapters(_user: User = Depends(get_current_user)):
    from app.services.runtime.registries.transport_registry import TRANSPORT_REGISTRY

    return ApiResponse(data=[
        {"id": spec.transport_id, "description": spec.description or ""}
        for spec in sorted(TRANSPORT_REGISTRY.all_transports(), key=lambda s: s.transport_id)
    ])


@router.get("/context-bridges", response_model=ApiResponse[list[dict]])
async def list_context_bridges(_user: User = Depends(get_current_user)):
    from app.services.runtime.registries.context_bridge_registry import (
        CONTEXT_BRIDGE_REGISTRY,
    )

    return ApiResponse(data=[
        {"id": spec.bridge_id, "description": spec.description or ""}
        for spec in sorted(CONTEXT_BRIDGE_REGISTRY.all_bridges(), key=lambda s: s.bridge_id)
    ])


@router.get("/channels", response_model=ApiResponse[list[dict]])
async def list_channels(_user: User = Depends(get_current_user)):
    from app.services.runtime.registries.channel_registry import CHANNEL_REGISTRY

    return ApiResponse(data=[
        {
            "id": spec.channel_id,
            "description": spec.description or "",
            "supports_rich_content": spec.supports_rich_content,
            "supports_bidirectional": spec.supports_bidirectional,
        }
        for spec in sorted(CHANNEL_REGISTRY.all_channels(), key=lambda s: s.channel_id)
    ])


@router.get("/hooks", response_model=ApiResponse[dict])
async def list_hooks(_user: User = Depends(get_current_user)):
    """已挂载的节点钩子。空字典说明这一轮没有任何插件注册钩子，不是故障。"""
    from app.services.runtime.hooks.manager import node_hook_manager

    return ApiResponse(data=node_hook_manager.describe())


@router.get("/middleware-pipeline", response_model=ApiResponse[dict])
async def get_middleware_pipeline(_user: User = Depends(get_current_user)):
    """消息中间件管道的执行顺序。顺序即语义，排查投递问题时先看它。"""
    from app.services.runtime.messaging.bus import message_bus

    return ApiResponse(data={"middlewares": message_bus.describe_pipeline()})
