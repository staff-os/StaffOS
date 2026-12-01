"""Instance-level member (user <-> instance many-to-many with role)."""

from enum import Enum

from sqlalchemy import ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class InstanceRole(str, Enum):
    admin = "admin"
    editor = "editor"
    user = "user"
    viewer = "viewer"
    # 隐式角色：实例开启全站共享（agent_visibility='global'）时，非成员自动获得。
    # 只覆盖智能体维度的只读与对话，不含 env_vars / 日志 / 备份等运维面。
    guest = "guest"


INSTANCE_ROLE_LEVEL: dict[str, int] = {
    "admin": 40,
    "editor": 30,
    "user": 20,
    "viewer": 10,
    "guest": 5,
}

# guest 只能由共享可见性隐式授予，禁止通过成员管理分配。
ASSIGNABLE_INSTANCE_ROLES: frozenset[str] = frozenset({
    InstanceRole.admin.value,
    InstanceRole.editor.value,
    InstanceRole.user.value,
    InstanceRole.viewer.value,
})


class InstanceMember(BaseModel):
    __tablename__ = "instance_members"
    __table_args__ = (
        Index("uq_instance_member_active", "instance_id", "user_id",
              unique=True, postgresql_where=text("deleted_at IS NULL")),
        Index("ix_instance_member_instance", "instance_id"),
        Index("ix_instance_member_user", "user_id"),
    )

    instance_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("instances.id"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False
    )
    role: Mapped[str] = mapped_column(
        String(16), default=InstanceRole.viewer, nullable=False
    )

    instance = relationship("Instance", back_populates="members")
    member_user = relationship("User")
