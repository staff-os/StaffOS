"""Portal-accessible engine listing endpoint."""

from fastapi import APIRouter, Depends

from app.core.security import get_current_user
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.instance_carrier import SHARED_HOST_RUNTIMES
from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY
from app.startup.seed import DEFAULT_REGISTRY_CONFIGS

router = APIRouter()


@router.get("", response_model=ApiResponse[list])
async def list_engines(_user: User = Depends(get_current_user)):
    engines = []
    for spec in RUNTIME_REGISTRY.all_runtimes():
        engines.append({
            "runtime_id": spec.runtime_id,
            "display_name": spec.display_name,
            "display_description": spec.display_description,
            "display_tags": list(spec.display_tags),
            "display_powered_by": spec.display_powered_by,
            "order": spec.order,
            "image_registry_key": spec.image_registry_key,
            "default_registry_url": DEFAULT_REGISTRY_CONFIGS.get(spec.image_registry_key, ""),
            "available": spec.available,
            # 能不能挂进共享宿主。不能的引擎在建实例向导里只能选独占容器 ——
            # 由后端这一份权威清单驱动，免得前端再硬编码一份跟着漂
            "shareable": spec.runtime_id in SHARED_HOST_RUNTIMES,
        })
    engines.sort(key=lambda r: r["order"])
    return ApiResponse(data=engines)
