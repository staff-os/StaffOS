"""Organization — 组织架构（机构/部门树）。

对齐 ebp `system` 服务的 `sys_security_org`（`SysOrg`），为后续从 ebp-gateway
同步机构做准备。注意这里的机构是**组织架构**，不是租户：业务表不带机构维度，
机构只表达单位/部门层级与人员归属，并限定管理端能看到的人员/机构范围。

`path` 对应 ebp 的 `org_style`：形如 ``<id>.<id>.`` 的物化路径，
查子树靠 ``path LIKE '<path>%'``，列表统一按 `path` 排序。
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel

# 机构/用户的数据来源：local 为本地维护，其余为外部权威源同步而来。
ORG_SOURCE_LOCAL = "local"
ORG_SOURCE_EBP = "ebp"


class Organization(BaseModel):
    __tablename__ = "organizations"
    __table_args__ = (
        # 同步幂等键：同一来源下 external_id 唯一
        Index(
            "uq_organizations_external",
            "source", "external_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND external_id IS NOT NULL"),
        ),
        Index("ix_organizations_path", "path"),
        Index("ix_organizations_parent", "parent_id"),
        Index("ix_organizations_code", "code"),
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    alias: Mapped[str | None] = mapped_column(String(256), nullable=True)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    code: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # 物化路径 `<id>.<id>.`，由 organization_service 维护，禁止外部直接改写
    path: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    level: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    job_grade: Mapped[str | None] = mapped_column(String(32), nullable=True)

    parent_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("organizations.id"), nullable=True,
    )

    # ── 外部同步预留 ──────────────────────────────────────
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ORG_SOURCE_LOCAL, server_default=ORG_SOURCE_LOCAL,
    )
    external_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    external_parent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    parent = relationship("Organization", remote_side="Organization.id", backref="children")

    @property
    def is_externally_managed(self) -> bool:
        """外部权威源托管的机构，本地不允许改由对方维护的字段。"""
        return self.source != ORG_SOURCE_LOCAL
