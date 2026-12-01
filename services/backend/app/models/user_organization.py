"""UserOrganization — 用户与机构的多对多归属。

对齐 ebp `sys_security_user_org`。`User.primary_org_id` 表达主机构
（对应 `SysUser.org`），这张表表达全部归属（对应 `SysUser.orgs`）；
主机构同时也会在这里留一条记录，保证按机构查人只查一处。
"""

from sqlalchemy import ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class UserOrganization(BaseModel):
    __tablename__ = "user_organizations"
    __table_args__ = (
        Index(
            "uq_user_organization",
            "user_id", "organization_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_user_organization_org", "organization_id"),
    )

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    organization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False,
    )
