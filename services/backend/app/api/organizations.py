"""Organization API — 机构（组织架构）维护。

读：所有登录用户可查，结果按各自的机构可见范围收敛（超管看全站）。
写：仅管理员，挂在独立的 write_router 上由 router.py 注入 require_admin。
"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import hooks
from app.core.deps import _get_current_user_dep, get_db, require_admin
from app.core.exceptions import NotFoundError
from app.models.user import User
from app.schemas.common import ApiResponse
from app.schemas.organization import (
    OrganizationCreate,
    OrganizationInfo,
    OrganizationNode,
    OrganizationUpdate,
)
from app.services import organization_service as svc

router = APIRouter()
write_router = APIRouter()


def _to_info(org, member_count: int = 0) -> OrganizationInfo:
    info = OrganizationInfo.model_validate(org)
    info.member_count = member_count
    return info


@router.get("/tree", response_model=ApiResponse[list[OrganizationNode]])
async def get_organization_tree(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_get_current_user_dep()),
):
    """机构树。父节点被可见范围截断时，子树顶端自动升为根，避免整棵子树消失。"""
    scope_paths = await svc.resolve_scope_paths(db, current_user)
    orgs = await svc.list_organizations(db, scope_paths=scope_paths)
    counts = await svc.count_direct_members(db, [o.id for o in orgs])

    def to_node(node: dict) -> OrganizationNode:
        org = node["org"]
        return OrganizationNode(
            **_to_info(org, counts.get(org.id, 0)).model_dump(),
            children=[to_node(c) for c in node["children"]],
        )

    return ApiResponse(data=[to_node(n) for n in svc.build_tree(orgs)])


@router.get("", response_model=ApiResponse[list[OrganizationInfo]])
async def list_organizations(
    keyword: str | None = Query(None, description="按名称/别名/编码模糊搜索"),
    parent_id: str | None = Query(None, description="只看该机构的直属下级"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_get_current_user_dep()),
):
    """扁平列出可见机构，按 path 排序（即树的前序顺序）。"""
    scope_paths = await svc.resolve_scope_paths(db, current_user)
    orgs = await svc.list_organizations(
        db, keyword=keyword, parent_id=parent_id, scope_paths=scope_paths,
    )
    counts = await svc.count_direct_members(db, [o.id for o in orgs])
    return ApiResponse(data=[_to_info(o, counts.get(o.id, 0)) for o in orgs])


@router.get("/{org_id}", response_model=ApiResponse[OrganizationInfo])
async def get_organization(
    org_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_get_current_user_dep()),
):
    org = await svc.get_organization(db, org_id)
    scope_paths = await svc.resolve_scope_paths(db, current_user)
    if not svc.is_within_scope(org, scope_paths):
        raise NotFoundError("机构不存在", "errors.org.not_found")
    counts = await svc.count_direct_members(db, [org.id])
    return ApiResponse(data=_to_info(org, counts.get(org.id, 0)))


# ── 写操作（require_admin 由 router.py 注入）──────────────


@write_router.post("", response_model=ApiResponse[OrganizationInfo])
async def create_organization(
    body: OrganizationCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    org = await svc.create_organization(
        db,
        name=body.name,
        parent_id=body.parent_id,
        alias=body.alias,
        description=body.description,
        code=body.code,
        job_grade=body.job_grade,
    )
    await hooks.emit(
        "operation_audit", action="org.created", target_type="organization",
        target_id=org.id, actor_id=current_user.id,
        details={"name": org.name, "parent_id": org.parent_id},
    )
    return ApiResponse(data=_to_info(org))


@write_router.patch("/{org_id}", response_model=ApiResponse[OrganizationInfo])
async def update_organization(
    org_id: str,
    body: OrganizationUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    org = await svc.get_organization(db, org_id)
    # parent_id 显式传 null 表示提为根机构，未传则不动层级
    parent_provided = "parent_id" in body.model_fields_set
    org = await svc.update_organization(
        db, org,
        name=body.name,
        alias=body.alias,
        description=body.description,
        code=body.code,
        job_grade=body.job_grade,
        parent_id=body.parent_id,
        parent_id_provided=parent_provided,
    )
    await hooks.emit(
        "operation_audit", action="org.updated", target_type="organization",
        target_id=org.id, actor_id=current_user.id,
        details=body.model_dump(exclude_unset=True),
    )
    return ApiResponse(data=_to_info(org))


@write_router.delete("/{org_id}", response_model=ApiResponse)
async def delete_organization(
    org_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    org = await svc.get_organization(db, org_id)
    name = org.name
    await svc.delete_organization(db, org)
    await hooks.emit(
        "operation_audit", action="org.deleted", target_type="organization",
        target_id=org_id, actor_id=current_user.id, details={"name": name},
    )
    return ApiResponse(message="机构已删除")
