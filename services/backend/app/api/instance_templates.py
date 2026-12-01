"""Instance template API routes."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import _get_current_user_dep, get_db
from app.schemas.common import ApiResponse, PaginatedResponse, Pagination
from app.schemas.instance_template import (
    InstanceTemplateCreate,
    InstanceTemplateFromInstance,
    InstanceTemplateUpdate,
    TemplatePreflightRequest,
)
from app.services import instance_template_service as svc

router = APIRouter()


@router.get("/instance-templates", response_model=PaginatedResponse)
async def list_templates(
    keyword: str | None = Query(None),
    featured: bool = Query(False),
    visibility: str | None = Query(None),
    category: str | None = Query(None, description="模板分类，如 research / document"),
    author: str | None = Query(None, description="platform=平台内置 / org / user"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    org_info=Depends(_get_current_user_dep()),
):
    items, total = await svc.list_templates(
        db, visibility=visibility, keyword=keyword, featured_only=featured,
        category=category, author=author, page=page, page_size=page_size,
    )
    return PaginatedResponse(
        data=[item.model_dump(mode="json") for item in items],
        pagination=Pagination(page=page, page_size=page_size, total=total),
    )


@router.get("/instance-templates/featured", response_model=ApiResponse)
async def featured_templates(
    db: AsyncSession = Depends(get_db),
    org_info=Depends(_get_current_user_dep()),
):
    items, _ = await svc.list_templates(db, featured_only=True, page=1, page_size=10)
    return ApiResponse(data=[item.model_dump(mode="json") for item in items])


@router.get("/instance-templates/{template_id}", response_model=ApiResponse)
async def get_template(
    template_id: str,
    db: AsyncSession = Depends(get_db),
    org_info=Depends(_get_current_user_dep()),
):
    _user = org_info
    item = await svc.get_template(db, template_id)
    return ApiResponse(data=item.model_dump(mode="json"))


@router.post("/instance-templates/{template_id}/preflight", response_model=ApiResponse)
async def preflight_template(
    template_id: str,
    body: TemplatePreflightRequest,
    db: AsyncSession = Depends(get_db),
    _user=Depends(_get_current_user_dep()),
):
    """创建前的就绪检查：引擎兼容性、必备技能、可选技能降级项、凭据与知识库。"""
    result = await svc.preflight_template(
        db, template_id, runtime=body.runtime, spec_key=body.spec_key,
    )
    return ApiResponse(data=result)


@router.post("/instance-templates", response_model=ApiResponse)
async def create_template(
    body: InstanceTemplateCreate,
    db: AsyncSession = Depends(get_db),
    org_info=Depends(_get_current_user_dep()),
):
    user = org_info
    item = await svc.create_template(db, body, user_id=user.id)
    return ApiResponse(data=item.model_dump(mode="json"))


@router.post("/instance-templates/from-instance/{instance_id}", response_model=ApiResponse)
async def create_from_instance(
    instance_id: str,
    body: InstanceTemplateFromInstance,
    db: AsyncSession = Depends(get_db),
    org_info=Depends(_get_current_user_dep()),
):
    user = org_info
    item = await svc.create_from_instance(db, instance_id, body, user_id=user.id)
    return ApiResponse(data=item.model_dump(mode="json"))


@router.put("/instance-templates/{template_id}", response_model=ApiResponse)
async def update_template(
    template_id: str,
    body: InstanceTemplateUpdate,
    db: AsyncSession = Depends(get_db),
    org_info=Depends(_get_current_user_dep()),
):
    _user = org_info
    item = await svc.update_template(db, template_id, body)
    return ApiResponse(data=item.model_dump(mode="json"))


@router.delete("/instance-templates/{template_id}", response_model=ApiResponse)
async def delete_template(
    template_id: str,
    db: AsyncSession = Depends(get_db),
    org_info=Depends(_get_current_user_dep()),
):
    _user = org_info
    result = await svc.delete_template(db, template_id)
    return ApiResponse(data=result)
