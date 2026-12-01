"""首启初始化接口（登录前可用，受 system_initialized 标志门控）。"""

import logging

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db
from app.core.exceptions import BadRequestError, ConflictError
from app.schemas.common import ApiResponse
from app.schemas.system_init import (
    ModelOption,
    SystemInitModelsRequest,
    SystemInitRequest,
    SystemInitResult,
    SystemInitStatus,
)
from app.services import system_init_service

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/system/init/status", response_model=ApiResponse[SystemInitStatus], tags=["系统"])
async def init_status(db: AsyncSession = Depends(get_db)):
    initialized, docker_ok = await system_init_service.get_init_status(db)
    return ApiResponse(data=SystemInitStatus(initialized=initialized, docker_available=docker_ok))


@router.post("/system/init/models", response_model=ApiResponse[list[ModelOption]], tags=["系统"])
async def init_models(body: SystemInitModelsRequest, db: AsyncSession = Depends(get_db)):
    """登录前向导：依据填写的 provider/key 拉取可选模型列表（仅未初始化时可用）。"""
    if await system_init_service.is_initialized(db):
        raise ConflictError("系统已初始化", "errors.system.already_initialized")
    try:
        models = await system_init_service.list_provider_models(
            body.provider, body.api_key, body.base_url, body.api_type,
        )
    except ValueError as exc:
        raise BadRequestError(str(exc), "errors.llm.model_fetch_failed")
    return ApiResponse(data=[ModelOption(**m) for m in models])


@router.post("/system/init", response_model=ApiResponse[SystemInitResult], tags=["系统"])
async def run_init(body: SystemInitRequest, db: AsyncSession = Depends(get_db)):
    if await system_init_service.is_initialized(db):
        raise ConflictError("系统已初始化", "errors.system.already_initialized")
    result = await system_init_service.run_initialization(body, db)
    return ApiResponse(data=result)
