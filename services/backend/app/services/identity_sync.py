"""外部身份源同步接缝 —— 机构与用户从外部权威源同步进来的统一入口。

本文件是**为后续与 ebp-gateway / system 集成预留的设计**，目前只落了契约与
幂等落库逻辑，没有任何真实的 HTTP 调用，也没有挂触发入口（定时任务 / 手动按钮 /
登录即同步都还没接）。默认 provider 为 ``local``，即不做外部同步。

设计要点：

* **幂等键** ``(source, external_id)`` —— 与 ebp `SysOrg.external_id` /
  `SysUser` 的外部主键对齐，模型上有 partial unique index 兜底。重复同步只更新
  不新增。
* **两阶段建树** —— 外部只给 ``external_parent_id``，本地 id 是 UUID，所以先按
  external_id 把机构全部落库，再回填 ``parent_id``，最后统一重算 ``path`` /
  ``level``。这与 ebp `OrgServiceImpl` 维护 `org_style` 的方式一致。
* **托管字段** —— 同步进来的记录 ``source != 'local'``，管理端不允许改身份字段
  与机构归属（见 ``organization_service`` / ``user_admin_service`` 里的
  ``externally_managed`` 校验），避免本地改动被下一次同步覆盖掉。

接 ebp 时要补的东西见 ``EbpIdentityProvider``。
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import Organization
from app.models.user import User, UserRole
from app.models.user_organization import UserOrganization

logger = logging.getLogger(__name__)


# ── 外部权威源的数据契约 ──────────────────────────────────


@dataclass(slots=True)
class ExternalOrg:
    """外部机构。字段对齐 ebp `SysOrg`。"""

    external_id: str
    name: str
    external_parent_id: str | None = None
    alias: str | None = None
    description: str | None = None
    code: str | None = None
    job_grade: str | None = None


@dataclass(slots=True)
class ExternalUser:
    """外部用户。字段对齐 ebp `SysUser`。

    ``org_external_ids`` 对应 `SysUser.orgs`（sys_security_user_org），
    ``primary_org_external_id`` 对应 `SysUser.org`。
    """

    external_id: str
    username: str
    name: str
    email: str | None = None
    phone: str | None = None
    employee_no: str | None = None
    job_title: str | None = None
    is_active: bool = True
    primary_org_external_id: str | None = None
    org_external_ids: list[str] = field(default_factory=list)


class IdentityProvider(Protocol):
    """外部身份源。实现方负责鉴权、分页与字段映射，只吐标准 dataclass。"""

    source: str

    async def fetch_organizations(self) -> list[ExternalOrg]: ...

    async def fetch_users(self) -> list[ExternalUser]: ...


# ── 幂等落库 ──────────────────────────────────────────────


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def sync_organizations(
    db: AsyncSession, provider: IdentityProvider,
) -> dict[str, int]:
    """把外部机构同步进来，返回 {"created": n, "updated": n}。

    先按 external_id upsert 全部机构，再回填 parent_id，最后重算整棵树的
    path/level —— 外部只给 external_parent_id，本地 id 是同步时才生成的。
    """
    external_orgs = await provider.fetch_organizations()
    if not external_orgs:
        return {"created": 0, "updated": 0}

    rows = await db.execute(
        select(Organization).where(
            Organization.source == provider.source,
            Organization.deleted_at.is_(None),
        )
    )
    by_external: dict[str, Organization] = {
        o.external_id: o for o in rows.scalars().all() if o.external_id
    }

    created = updated = 0
    for ext in external_orgs:
        org = by_external.get(ext.external_id)
        if org is None:
            org = Organization(
                source=provider.source,
                external_id=ext.external_id,
                path="",
                level=1,
            )
            db.add(org)
            by_external[ext.external_id] = org
            created += 1
        else:
            updated += 1
        org.name = ext.name
        org.alias = ext.alias
        org.description = ext.description
        org.code = ext.code
        org.job_grade = ext.job_grade
        org.external_parent_id = ext.external_parent_id
        org.last_synced_at = _now()

    await db.flush()

    # 阶段二：external_parent_id → parent_id
    for org in by_external.values():
        parent = by_external.get(org.external_parent_id) if org.external_parent_id else None
        org.parent_id = parent.id if parent else None

    _recompute_tree(list(by_external.values()))
    await db.commit()
    logger.info(
        "身份同步：机构 source=%s created=%d updated=%d", provider.source, created, updated,
    )
    return {"created": created, "updated": updated}


def _recompute_tree(orgs: list[Organization]) -> None:
    """按 parent_id 关系重算整批机构的 path / level。"""
    by_id = {o.id: o for o in orgs}
    children: dict[str | None, list[Organization]] = {}
    for org in orgs:
        parent_key = org.parent_id if org.parent_id in by_id else None
        children.setdefault(parent_key, []).append(org)

    stack: list[tuple[Organization, str, int]] = [
        (o, "", 1) for o in children.get(None, [])
    ]
    while stack:
        org, parent_path, level = stack.pop()
        org.path = f"{parent_path}{org.id}."
        org.level = level
        for child in children.get(org.id, []):
            stack.append((child, org.path, level + 1))


async def sync_users(db: AsyncSession, provider: IdentityProvider) -> dict[str, int]:
    """把外部用户同步进来，返回 {"created": n, "updated": n}。

    机构归属按 external_id 映射到本地机构；映射不到的外部机构直接跳过，
    等下一轮机构同步补齐。密码不同步 —— 外部账号走 SSO，本地不存密码。
    """
    external_users = await provider.fetch_users()
    if not external_users:
        return {"created": 0, "updated": 0}

    org_rows = await db.execute(
        select(Organization).where(
            Organization.source == provider.source,
            Organization.deleted_at.is_(None),
        )
    )
    org_by_external: dict[str, Organization] = {
        o.external_id: o for o in org_rows.scalars().all() if o.external_id
    }

    user_rows = await db.execute(
        select(User).where(
            User.source == provider.source,
            User.deleted_at.is_(None),
        )
    )
    by_external: dict[str, User] = {
        u.external_id: u for u in user_rows.scalars().all() if u.external_id
    }

    created = updated = 0
    for ext in external_users:
        user = by_external.get(ext.external_id)
        if user is None:
            user = User(
                source=provider.source,
                external_id=ext.external_id,
                role=UserRole.user.value,
            )
            db.add(user)
            by_external[ext.external_id] = user
            created += 1
        else:
            updated += 1

        user.name = ext.name
        user.username = ext.username
        user.email = ext.email
        user.phone = ext.phone
        user.employee_no = ext.employee_no
        user.job_title = ext.job_title
        user.is_active = ext.is_active
        user.last_synced_at = _now()

        primary = org_by_external.get(ext.primary_org_external_id or "")
        user.primary_org_id = primary.id if primary else None

        await db.flush()
        target_org_ids = {
            org_by_external[e].id for e in ext.org_external_ids if e in org_by_external
        }
        if primary:
            target_org_ids.add(primary.id)
        await _sync_user_org_links(db, user, target_org_ids)

    await db.commit()
    logger.info(
        "身份同步：用户 source=%s created=%d updated=%d", provider.source, created, updated,
    )
    return {"created": created, "updated": updated}


async def _sync_user_org_links(
    db: AsyncSession, user: User, target_org_ids: set[str],
) -> None:
    links = await db.execute(
        select(UserOrganization).where(
            UserOrganization.user_id == user.id,
            UserOrganization.deleted_at.is_(None),
        )
    )
    existing = list(links.scalars().all())
    for link in existing:
        if link.organization_id not in target_org_ids:
            link.soft_delete()
    kept = {link.organization_id for link in existing if link.organization_id in target_org_ids}
    for org_id in target_org_ids - kept:
        db.add(UserOrganization(user_id=user.id, organization_id=org_id))


# ── ebp 实现（待接线）─────────────────────────────────────


class EbpIdentityProvider:
    """从 ebp `system` 服务拉取机构与用户。**尚未实现。**

    接线时要做的事：

    1. 配置服务地址与鉴权 —— ebp 走 `ebp-gateway` 统一认证，需要新增
       ``EBP_SYSTEM_BASE_URL`` 等配置项。
    2. ``fetch_organizations`` 调 ``GET sys/security/org``（分页复合查询，见
       `system-service` 的 `OrgController.page`），把 `SysOrg` 映射成
       ``ExternalOrg``：``id → external_id``、``parent.id → external_parent_id``、
       ``org_name/org_alias/org_desc/org_code/job_grade`` 一一对应。
    3. ``fetch_users`` 调 ``GET sys/security/user``（`UserController`），把
       `SysUser` 映射成 ``ExternalUser``：``userName → username``、
       ``realName → name``、``tel → phone``、``empNo → employee_no``、
       ``jobs → job_title``、``isValid == 0 → is_active``、
       ``org.id → primary_org_external_id``、``orgs[].id → org_external_ids``。
    4. 决定触发方式。ebp 侧 `OAuth2IOTClientService.syncUser` 是登录即同步
       （无用户则创建、有则更新），可以照搬到本项目的 SSO 回调里；全量拉取则
       另配定时任务。
    """

    source = "ebp"

    async def fetch_organizations(self) -> list[ExternalOrg]:
        raise NotImplementedError("ebp 机构同步尚未接线")

    async def fetch_users(self) -> list[ExternalUser]:
        raise NotImplementedError("ebp 用户同步尚未接线")


def get_provider() -> IdentityProvider | None:
    """按配置返回身份源实现，``local`` 返回 None 表示不做外部同步。"""
    from app.core.config import settings

    source = (settings.IDENTITY_PROVIDER or "local").strip().lower()
    if source in ("", "local"):
        return None
    if source == "ebp":
        return EbpIdentityProvider()
    logger.warning("未知的身份源配置 IDENTITY_PROVIDER=%s，按 local 处理", source)
    return None
