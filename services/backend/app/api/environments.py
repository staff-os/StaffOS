"""托管环境 Environment 端点。

路由形状对位 Managed Agents 的 ``/v1/environments``：list / create / retrieve /
update / archive / delete，外加一个我们自己的 ``package-manifest``（官方是在
沙箱启动前现装，我们走镜像烘焙，清单要能被构建流水线取走）。

读写分离成两个 router：读给所有登录用户（建智能体时要挑环境），写给管理员。
"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db
from app.core.exceptions import NotFoundError
from app.core.security import get_current_user
from app.models.user import User
from app.schemas.common import ApiResponse
from app.schemas.environment import (
    CloudConfig,
    EnvironmentCreate,
    EnvironmentInfo,
    EnvironmentUpdate,
    parse_config,
)
from app.services import environment_service

environment_read_router = APIRouter()
environment_write_router = APIRouter()


@environment_read_router.get("", response_model=ApiResponse[list[EnvironmentInfo]])
async def list_environments(
    include_archived: bool = Query(
        False, description="是否包含已归档环境。归档环境只读，不能挂给新智能体",
    ),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    rows = await environment_service.list_environments(
        db, include_archived=include_archived, org_id=user.primary_org_id,
    )
    return ApiResponse(data=[await environment_service.to_info(r, db) for r in rows])


@environment_read_router.get("/{env_id}", response_model=ApiResponse[EnvironmentInfo])
async def get_environment(
    env_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    env = await environment_service.get_environment(env_id, db)
    return ApiResponse(data=await environment_service.to_info(env, db))


@environment_read_router.get("/{env_id}/package-manifest", response_model=ApiResponse[dict])
async def get_package_manifest(
    env_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """按包管理器分组的安装清单，供镜像构建流水线消费。

    顺序是字母序（apt、cargo、gem、go、npm、pip），与官方「多个包管理器按字母
    顺序运行」一致——构建脚本照单执行即可。
    """
    env = await environment_service.get_environment(env_id, db)
    cfg = parse_config(env.config)
    if not isinstance(cfg, CloudConfig):
        raise NotFoundError(
            "自托管环境不声明预装软件包", "errors.environment.no_packages",
        )
    return ApiResponse(data={
        "environment_id": env.id,
        "config_hash": env.config_hash,
        "manifest": cfg.packages.as_manifest(),
    })


@environment_write_router.post("", response_model=ApiResponse[EnvironmentInfo])
async def create_environment(
    body: EnvironmentCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    env = await environment_service.create_environment(
        name=body.name,
        description=body.description,
        config=body.config,
        user_id=user.id,
        db=db,
        org_id=user.primary_org_id,
    )
    await db.commit()
    return ApiResponse(data=await environment_service.to_info(env, db))


@environment_write_router.patch("/{env_id}", response_model=ApiResponse[EnvironmentInfo])
async def update_environment(
    env_id: str,
    body: EnvironmentUpdate,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    env = await environment_service.update_environment(
        env_id, db,
        name=body.name,
        description=body.description,
        config=body.config,
    )
    await db.commit()
    return ApiResponse(data=await environment_service.to_info(env, db))


@environment_write_router.post("/{env_id}/archive", response_model=ApiResponse[EnvironmentInfo])
async def archive_environment(
    env_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """归档：只读，存量实例继续跑，但不能再改、不能挂给新智能体。"""
    env = await environment_service.archive_environment(env_id, db)
    await db.commit()
    return ApiResponse(data=await environment_service.to_info(env, db))


@environment_write_router.delete("/{env_id}", response_model=ApiResponse[dict])
async def delete_environment(
    env_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """删除。仍被实例或会话引用时返回 409，请改用归档。"""
    await environment_service.delete_environment(env_id, db)
    await db.commit()
    return ApiResponse(data={"deleted": True})
