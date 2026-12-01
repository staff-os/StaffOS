"""add host_instance_id to instances

共享宿主模式：一个 qwenpaw 容器同时承载多个实例，每个实例是容器里的一个
agent。该列为空表示实例自己独占一个容器（存量实例全部如此），非空表示实例
客居在该宿主容器里，没有自己的容器 / 端口 / PVC。

不加外键：实例是软删的，外键约束在 soft_delete 面前不生效，宿主与客居的
引用完整性由 instance_carrier 与 delete_instance 的前置检查保证。加索引是
为了「宿主还有哪些客居」这个删除前检查能走索引。

Revision ID: b3f5d2a91c07
Revises: a7c1e93d4b28
Create Date: 2026-08-10

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b3f5d2a91c07"
down_revision: str | None = "a7c1e93d4b28"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "instances",
        sa.Column("host_instance_id", sa.String(length=36), nullable=True),
    )
    op.create_index(
        "ix_instances_host_instance_id", "instances", ["host_instance_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_instances_host_instance_id", table_name="instances")
    op.drop_column("instances", "host_instance_id")
