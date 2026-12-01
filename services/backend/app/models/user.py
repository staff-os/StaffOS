"""User model."""

from datetime import datetime
from enum import Enum

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel

# 账号来源：local 为本地维护，其余为外部权威源（如 ebp）同步而来。
USER_SOURCE_LOCAL = "local"
USER_SOURCE_EBP = "ebp"


class UserRole(str, Enum):
    admin = "admin"
    user = "user"


class User(BaseModel):
    __tablename__ = "users"
    __table_args__ = (
        Index(
            "uq_users_username", "username",
            unique=True, postgresql_where=text("deleted_at IS NULL"),
        ),
        # 同步幂等键：同一来源下 external_id 唯一
        Index(
            "uq_users_external", "source", "external_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND external_id IS NOT NULL"),
        ),
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    email: Mapped[str | None] = mapped_column(String(256), unique=True, nullable=True)
    phone: Mapped[str | None] = mapped_column(String(32), unique=True, nullable=True)
    username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(256), nullable=True)
    avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    role: Mapped[str] = mapped_column(String(16), default=UserRole.user, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, server_default="false",
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    is_super_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, server_default="false")

    # ── 组织架构归属（对齐 ebp SysUser）────────────────────
    # primary_org_id 对应 SysUser.org（主机构）；全部归属见 user_organizations 表。
    primary_org_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("organizations.id"), nullable=True, index=True,
    )
    employee_no: Mapped[str | None] = mapped_column(String(64), nullable=True)  # SysUser.empNo
    job_title: Mapped[str | None] = mapped_column(String(128), nullable=True)  # SysUser.jobs

    # ── 外部同步预留 ──────────────────────────────────────
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default=USER_SOURCE_LOCAL, server_default=USER_SOURCE_LOCAL,
    )
    external_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # relationships
    clusters = relationship("Cluster", back_populates="creator", foreign_keys="Cluster.created_by")
    instances = relationship("Instance", back_populates="creator", foreign_keys="Instance.created_by")
    oauth_connections = relationship("UserOAuthConnection", back_populates="user", cascade="all, delete-orphan")
    # 与 oauth_connections 一样保持惰性，调用方按需 selectinload，避免拖慢认证热路径。
    primary_org = relationship("Organization", foreign_keys=[primary_org_id])
    organizations = relationship(
        "Organization",
        secondary="user_organizations",
        primaryjoin="and_(User.id == UserOrganization.user_id, UserOrganization.deleted_at.is_(None))",
        secondaryjoin="and_(Organization.id == UserOrganization.organization_id, Organization.deleted_at.is_(None))",
        viewonly=True,
        order_by="Organization.path",
    )

    @property
    def is_externally_managed(self) -> bool:
        """外部权威源托管的账号，本地不允许改由对方维护的字段。"""
        return self.source != USER_SOURCE_LOCAL
