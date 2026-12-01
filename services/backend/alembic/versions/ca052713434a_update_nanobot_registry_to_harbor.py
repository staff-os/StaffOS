"""update_nanobot_registry_to_harbor

Revision ID: ca052713434a
Revises: ade94142ed08
Create Date: 2026-05-14 09:39:07.616841

迁移说明：
将 system_configs 表中的 image_registry_nanobot 配置（轻量工作引擎镜像仓库）
从火山引擎容器镜像服务迁移到私有 Harbor 仓库，提升镜像拉取速度和稳定性。

仅迁移仍指向旧火山地址的记录，避免覆盖管理员自定义的私有镜像仓库配置。

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'ca052713434a'
down_revision: Union[str, Sequence[str], None] = 'ade94142ed08'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_NANOBOT_REGISTRY = "legacy-registry.example.com/public/staffos-nanobot"
NEW_NANOBOT_REGISTRY = "registry.example.com/staffos/staffos-nanobot"


def upgrade() -> None:
    """将轻量工作引擎的镜像仓库地址更新为 Harbor。"""
    conn = op.get_bind()
    sc = sa.table(
        "system_configs",
        sa.column("key", sa.String),
        sa.column("value", sa.String),
        sa.column("deleted_at", sa.DateTime),
    )

    result = conn.execute(
        sa.update(sc)
        .where(sc.c.key == "image_registry_nanobot")
        .where(sc.c.value == OLD_NANOBOT_REGISTRY)
        .where(sc.c.deleted_at.is_(None))
        .values(value=NEW_NANOBOT_REGISTRY)
    )

    if result.rowcount > 0:
        print(
            f"已将 image_registry_nanobot 从 {OLD_NANOBOT_REGISTRY} 更新为 {NEW_NANOBOT_REGISTRY}"
        )


def downgrade() -> None:
    """回退到火山引擎容器镜像服务地址。"""
    conn = op.get_bind()
    sc = sa.table(
        "system_configs",
        sa.column("key", sa.String),
        sa.column("value", sa.String),
        sa.column("deleted_at", sa.DateTime),
    )

    conn.execute(
        sa.update(sc)
        .where(sc.c.key == "image_registry_nanobot")
        .where(sc.c.value == NEW_NANOBOT_REGISTRY)
        .where(sc.c.deleted_at.is_(None))
        .values(value=OLD_NANOBOT_REGISTRY)
    )

    print(f"已将 image_registry_nanobot 回退为 {OLD_NANOBOT_REGISTRY}")
