"""新增机构组织架构与用户机构归属

去多租户后管理端没有了人员入口。这条迁移按 ebp `system` 服务的 sys_security_org /
sys_security_user 结构重建**组织架构**（不是租户）：机构树 + 用户机构归属，
并预留外部同步用的 source / external_id 字段。

`organizations` 这个表名被多租户遗留占着（上一条迁移 6762caca8007 明确说这些表
"真要清另开一次"），这里就是那一次：先按外键顺序 drop 掉整套多租户遗留表
（CE 侧模型早已全部不加载），再以新语义重建 organizations。

**破坏性**：被 drop 的表内数据不可恢复，downgrade 不会重建它们。

Revision ID: 37fad0bfb282
Revises: 1016e5175a0d
Create Date: 2026-08-08 15:26:30.041298

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '37fad0bfb282'
down_revision: Union[str, Sequence[str], None] = '1016e5175a0d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# 多租户遗留表，按外键依赖顺序排列（子表在前）。各部署环境残留情况不一，统一 IF EXISTS。
LEGACY_MULTI_TENANT_TABLES = (
    "admin_memberships",
    "org_memberships",
    "org_oauth_bindings",
    "invitations",
    "ldap_configs",
    "roles",
    "organizations",
    "plans",
)


def upgrade() -> None:
    """Upgrade schema."""
    # ── 1. 清掉多租户遗留表，腾出 organizations 这个名字 ──
    for table in LEGACY_MULTI_TENANT_TABLES:
        op.execute(f'DROP TABLE IF EXISTS "{table}" CASCADE')

    # ── 2. 机构（组织架构树）──
    # path 是物化路径 `<id>.<id>.`，对应 ebp SysOrg.org_style，查子树靠前缀 LIKE。
    op.create_table(
        "organizations",
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("alias", sa.String(length=256), nullable=True),
        sa.Column("description", sa.String(length=512), nullable=True),
        sa.Column("code", sa.String(length=64), nullable=True),
        sa.Column("path", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("level", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("job_grade", sa.String(length=32), nullable=True),
        sa.Column("parent_id", sa.String(length=36), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False, server_default="local"),
        sa.Column("external_id", sa.String(length=64), nullable=True),
        sa.Column("external_parent_id", sa.String(length=64), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["parent_id"], ["organizations.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_organizations_deleted_at", "organizations", ["deleted_at"])
    op.create_index("ix_organizations_code", "organizations", ["code"])
    op.create_index("ix_organizations_parent", "organizations", ["parent_id"])
    op.create_index("ix_organizations_path", "organizations", ["path"])
    op.create_index(
        "uq_organizations_external", "organizations", ["source", "external_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND external_id IS NOT NULL"),
    )

    # ── 3. 用户机构归属（对应 sys_security_user_org）──
    op.create_table(
        "user_organizations",
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_organizations_deleted_at", "user_organizations", ["deleted_at"])
    op.create_index("ix_user_organization_org", "user_organizations", ["organization_id"])
    op.create_index(
        "uq_user_organization", "user_organizations", ["user_id", "organization_id"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )

    # ── 4. 用户补机构归属与同步字段（对应 SysUser 的 org / empNo / jobs）──
    op.add_column("users", sa.Column("primary_org_id", sa.String(length=36), nullable=True))
    op.add_column("users", sa.Column("employee_no", sa.String(length=64), nullable=True))
    op.add_column("users", sa.Column("job_title", sa.String(length=128), nullable=True))
    op.add_column("users", sa.Column("source", sa.String(length=16), nullable=False, server_default="local"))
    op.add_column("users", sa.Column("external_id", sa.String(length=64), nullable=True))
    op.add_column("users", sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_users_primary_org_id", "users", ["primary_org_id"])
    op.create_index(
        "uq_users_external", "users", ["source", "external_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND external_id IS NOT NULL"),
    )
    op.create_foreign_key(
        "fk_users_primary_org_id", "users", "organizations", ["primary_org_id"], ["id"],
    )


def downgrade() -> None:
    """Downgrade schema.

    只回退本次新增的结构。被 drop 的多租户遗留表不重建 —— 它们没有对应的 ORM
    模型，重建出来也是空壳，数据已随 upgrade 一并丢失。
    """
    op.drop_constraint("fk_users_primary_org_id", "users", type_="foreignkey")
    op.drop_index("uq_users_external", table_name="users")
    op.drop_index("ix_users_primary_org_id", table_name="users")
    op.drop_column("users", "last_synced_at")
    op.drop_column("users", "external_id")
    op.drop_column("users", "source")
    op.drop_column("users", "job_title")
    op.drop_column("users", "employee_no")
    op.drop_column("users", "primary_org_id")

    op.drop_table("user_organizations")
    op.drop_table("organizations")
