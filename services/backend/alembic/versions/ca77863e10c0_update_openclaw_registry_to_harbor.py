"""update_openclaw_registry_to_harbor

Revision ID: ca77863e10c0
Revises: 5f6385e34fee
Create Date: 2026-04-16 18:19:15.619592

迁移说明：
将 system_configs 表中的 image_registry 配置从火山引擎容器镜像服务
迁移到私有 Harbor 仓库，提升镜像拉取速度和稳定性。

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'ca77863e10c0'
down_revision: Union[str, Sequence[str], None] = '5f6385e34fee'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_OPENCLAW_REGISTRY = "legacy-registry.example.com/public/staffos-openclaw"
NEW_OPENCLAW_REGISTRY = "registry.example.com/staffos/staffos-openclaw"


def upgrade() -> None:
    """将全能工作引擎的镜像仓库地址更新为 Harbor。"""
    conn = op.get_bind()
    sc = sa.table(
        "system_configs",
        sa.column("key", sa.String),
        sa.column("value", sa.String),
        sa.column("deleted_at", sa.DateTime),
    )

    # 更新已存在的 image_registry 配置
    result = conn.execute(
        sa.update(sc)
        .where(sc.c.key == "image_registry")
        .where(sc.c.deleted_at.is_(None))
        .values(value=NEW_OPENCLAW_REGISTRY)
    )

    if result.rowcount > 0:
        print(f"已将 image_registry 从 {OLD_OPENCLAW_REGISTRY} 更新为 {NEW_OPENCLAW_REGISTRY}")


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
        .where(sc.c.key == "image_registry")
        .where(sc.c.deleted_at.is_(None))
        .values(value=OLD_OPENCLAW_REGISTRY)
    )

    print(f"已将 image_registry 回退为 {OLD_OPENCLAW_REGISTRY}")
