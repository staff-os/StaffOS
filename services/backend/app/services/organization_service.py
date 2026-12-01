"""Organization service — 机构（组织架构）树的维护与可见范围解析。

树结构用物化路径表达：``Organization.path`` 形如 ``<id>.<id>.``，与 ebp
`SysOrg.org_style` 语义一致。查子树靠 ``path LIKE '<path>%'``，列表按 `path`
排序即为树的前序遍历顺序。path/level 只由本模块维护，接口层不接受写入。

可见范围（``resolve_scope_paths``）目前只作用于机构与人员管理面：超管看全站，
其余人按自己所属机构的 path 前缀收敛。业务资源（实例/项目/工作区）仍走各自的
成员制，不受机构影响。
"""

import logging

from sqlalchemy import Select, false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.models.organization import ORG_SOURCE_LOCAL, Organization
from app.models.user import User
from app.models.user_organization import UserOrganization

logger = logging.getLogger(__name__)


# ── 可见范围 ──────────────────────────────────────────────


async def resolve_scope_paths(db: AsyncSession, user: User) -> list[str] | None:
    """返回当前用户的机构可见范围，None 表示不限。

    对应 ebp `CurrentUserService.getOrgStyle`：超管不限；其余人取自己全部
    机构（主机构 + 多机构）的 path，能看到这些机构及其所有子孙。
    没有任何机构归属时返回空列表，表示看不到任何机构。
    """
    if user.is_super_admin:
        return None

    org_ids: set[str] = set()
    if user.primary_org_id:
        org_ids.add(user.primary_org_id)
    rows = await db.execute(
        select(UserOrganization.organization_id).where(
            UserOrganization.user_id == user.id,
            UserOrganization.deleted_at.is_(None),
        )
    )
    org_ids.update(rows.scalars().all())
    if not org_ids:
        return []

    paths = await db.execute(
        select(Organization.path).where(
            Organization.id.in_(org_ids),
            Organization.deleted_at.is_(None),
        )
    )
    return [p for p in paths.scalars().all() if p]


def apply_scope_filter(stmt: Select, scope_paths: list[str] | None) -> Select:
    """把可见范围叠加到机构查询上。None 不限，空列表命中不了任何行。"""
    if scope_paths is None:
        return stmt
    if not scope_paths:
        return stmt.where(false())
    return stmt.where(or_(*[Organization.path.like(f"{p}%") for p in scope_paths]))


def is_within_scope(org: Organization, scope_paths: list[str] | None) -> bool:
    """判断单个机构是否落在可见范围内。"""
    if scope_paths is None:
        return True
    return any(org.path.startswith(p) for p in scope_paths)


# ── 查询 ──────────────────────────────────────────────────


async def get_organization(db: AsyncSession, org_id: str) -> Organization:
    org = await db.scalar(
        select(Organization).where(
            Organization.id == org_id,
            Organization.deleted_at.is_(None),
        )
    )
    if org is None:
        raise NotFoundError("机构不存在", "errors.org.not_found")
    return org


async def list_organizations(
    db: AsyncSession,
    *,
    keyword: str | None = None,
    parent_id: str | None = None,
    scope_paths: list[str] | None = None,
) -> list[Organization]:
    """按可见范围列出机构，结果按 path 排序（即树的前序顺序）。"""
    stmt = select(Organization).where(Organization.deleted_at.is_(None))
    stmt = apply_scope_filter(stmt, scope_paths)
    if keyword and keyword.strip():
        pattern = f"%{keyword.strip()}%"
        stmt = stmt.where(
            or_(
                Organization.name.ilike(pattern),
                Organization.alias.ilike(pattern),
                Organization.code.ilike(pattern),
            )
        )
    if parent_id is not None:
        stmt = stmt.where(Organization.parent_id == (parent_id or None))
    stmt = stmt.order_by(Organization.path)
    return list((await db.execute(stmt)).scalars().all())


async def count_direct_members(db: AsyncSession, org_ids: list[str]) -> dict[str, int]:
    """统计各机构的直属人数（主机构算作直属），用于树上挂人数。"""
    if not org_ids:
        return {}
    rows = await db.execute(
        select(UserOrganization.organization_id, func.count(func.distinct(UserOrganization.user_id)))
        .join(User, User.id == UserOrganization.user_id)
        .where(
            UserOrganization.organization_id.in_(org_ids),
            UserOrganization.deleted_at.is_(None),
            User.deleted_at.is_(None),
        )
        .group_by(UserOrganization.organization_id)
    )
    return dict(rows.all())


def build_tree(orgs: list[Organization]) -> list[dict]:
    """扁平列表拼树，对应 ebp `OrgController.my` 的拼树逻辑。

    父节点不在结果集里的（可见范围截断导致）当作根节点返回，避免整棵子树丢失。
    """
    nodes: dict[str, dict] = {
        o.id: {"org": o, "children": []} for o in orgs
    }
    roots: list[dict] = []
    for org in orgs:
        node = nodes[org.id]
        parent = nodes.get(org.parent_id) if org.parent_id else None
        if parent is None:
            roots.append(node)
        else:
            parent["children"].append(node)
    return roots


# ── 写入 ──────────────────────────────────────────────────


def _compose_path(parent: Organization | None, org_id: str) -> str:
    """对应 OrgServiceImpl：有父级则拼在父级 path 后，否则自成根。"""
    return f"{parent.path}{org_id}." if parent is not None else f"{org_id}."


async def create_organization(
    db: AsyncSession,
    *,
    name: str,
    parent_id: str | None = None,
    alias: str | None = None,
    description: str | None = None,
    code: str | None = None,
    job_grade: str | None = None,
) -> Organization:
    """新建机构。path/level 在 flush 拿到 id 后回填。"""
    if not name or not name.strip():
        raise BadRequestError("机构名称不能为空", "errors.org.name_required")

    parent: Organization | None = None
    if parent_id:
        parent = await get_organization(db, parent_id)

    org = Organization(
        name=name.strip(),
        alias=alias,
        description=description,
        code=code,
        job_grade=job_grade,
        parent_id=parent.id if parent else None,
        source=ORG_SOURCE_LOCAL,
        path="",
        level=1,
    )
    db.add(org)
    await db.flush()

    org.path = _compose_path(parent, org.id)
    org.level = (parent.level + 1) if parent else 1
    await db.commit()
    await db.refresh(org)
    return org


async def _load_subtree(db: AsyncSession, org: Organization) -> list[Organization]:
    """取该机构的全部子孙（不含自身），按 path 排序保证父先于子。"""
    rows = await db.execute(
        select(Organization)
        .where(
            Organization.path.like(f"{org.path}%"),
            Organization.id != org.id,
            Organization.deleted_at.is_(None),
        )
        .order_by(Organization.path)
    )
    return list(rows.scalars().all())


async def update_organization(
    db: AsyncSession,
    org: Organization,
    *,
    name: str | None = None,
    alias: str | None = None,
    description: str | None = None,
    code: str | None = None,
    job_grade: str | None = None,
    parent_id: str | None = None,
    parent_id_provided: bool = False,
) -> Organization:
    """更新机构。改父级时连同全部子孙重算 path/level。"""
    if org.is_externally_managed and (name is not None or code is not None or parent_id_provided):
        raise BadRequestError(
            "该机构由外部系统同步维护，名称、编码与层级不可在本地修改",
            "errors.org.externally_managed",
        )

    if name is not None:
        if not name.strip():
            raise BadRequestError("机构名称不能为空", "errors.org.name_required")
        org.name = name.strip()
    if alias is not None:
        org.alias = alias
    if description is not None:
        org.description = description
    if code is not None:
        org.code = code
    if job_grade is not None:
        org.job_grade = job_grade

    if parent_id_provided and (parent_id or None) != org.parent_id:
        await _move_organization(db, org, parent_id or None)

    await db.commit()
    await db.refresh(org)
    return org


async def _move_organization(
    db: AsyncSession, org: Organization, new_parent_id: str | None,
) -> None:
    """把机构挂到新父级下，重算自身与全部子孙的 path/level。"""
    new_parent: Organization | None = None
    if new_parent_id:
        new_parent = await get_organization(db, new_parent_id)
        if new_parent.id == org.id or new_parent.path.startswith(org.path):
            raise BadRequestError(
                "不能把机构移动到它自己或其下级机构之下", "errors.org.cycle_detected",
            )

    descendants = await _load_subtree(db, org)
    old_path, old_level = org.path, org.level

    org.parent_id = new_parent.id if new_parent else None
    org.path = _compose_path(new_parent, org.id)
    org.level = (new_parent.level + 1) if new_parent else 1

    delta = org.level - old_level
    for child in descendants:
        child.path = org.path + child.path[len(old_path):]
        child.level = child.level + delta


async def delete_organization(db: AsyncSession, org: Organization) -> None:
    """软删机构。有下级机构或在册人员时拒绝，避免出现孤儿节点。"""
    child_count = await db.scalar(
        select(func.count()).select_from(Organization).where(
            Organization.parent_id == org.id,
            Organization.deleted_at.is_(None),
        )
    )
    if child_count:
        raise ConflictError("该机构下还有下级机构，请先处理", "errors.org.has_children")

    member_count = await db.scalar(
        select(func.count(func.distinct(UserOrganization.user_id)))
        .join(User, User.id == UserOrganization.user_id)
        .where(
            UserOrganization.organization_id == org.id,
            UserOrganization.deleted_at.is_(None),
            User.deleted_at.is_(None),
        )
    )
    if member_count:
        raise ConflictError("该机构下还有人员，请先调整归属", "errors.org.has_members")

    org.soft_delete()
    await db.commit()
