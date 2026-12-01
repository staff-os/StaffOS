"""soft_delete_nanobot_registry_config

Revision ID: 9e3dd9f85a1f
Revises: 3d76dc7e1e53
Create Date: 2026-07-11 17:17:29.659853

迁移说明：
轻量工作引擎 nanobot 已下线，软删除 system_configs 表中遗留的
image_registry_nanobot 配置行（设置 deleted_at），避免残留无效配置。

仅软删除仍处于活跃状态的记录，回退时恢复为活跃状态。

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9e3dd9f85a1f'
down_revision: Union[str, Sequence[str], None] = '3d76dc7e1e53'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _system_configs_table() -> sa.Table:
    return sa.table(
        "system_configs",
        sa.column("key", sa.String),
        sa.column("deleted_at", sa.DateTime),
    )


def upgrade() -> None:
    """软删除遗留的 image_registry_nanobot 配置。"""
    conn = op.get_bind()
    sc = _system_configs_table()

    result = conn.execute(
        sa.update(sc)
        .where(sc.c.key == "image_registry_nanobot")
        .where(sc.c.deleted_at.is_(None))
        .values(deleted_at=sa.func.now())
    )

    if result.rowcount > 0:
        print("已软删除遗留配置 image_registry_nanobot")


def downgrade() -> None:
    """恢复被软删除的 image_registry_nanobot 配置。"""
    conn = op.get_bind()
    sc = _system_configs_table()

    conn.execute(
        sa.update(sc)
        .where(sc.c.key == "image_registry_nanobot")
        .where(sc.c.deleted_at.is_not(None))
        .values(deleted_at=None)
    )
