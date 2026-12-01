"""instance gateway token rotation

Revision ID: b7e41d0c9a52
Revises: ac3adf2f8349
Create Date: 2026-09-05 16:20:00.000000

只加两列。这里不用 autogenerate 的产物：仓库里 model 与 DB 有一批既有漂移
（会顺带删三张表与 clusters 的七个列），跟着落地会直接删掉线上数据。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'b7e41d0c9a52'
down_revision: Union[str, Sequence[str], None] = 'ac3adf2f8349'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'instances',
        sa.Column('wp_api_key_previous', sa.String(length=96), nullable=True),
    )
    op.add_column(
        'instances',
        sa.Column(
            'wp_api_key_rotated_at',
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    # 网关每次请求都要按旧 token 查一次（当前 token 没命中时），没索引就是全表扫。
    op.create_index(
        'ix_instances_wp_api_key_previous', 'instances',
        ['wp_api_key_previous'], unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_instances_wp_api_key_previous', table_name='instances')
    op.drop_column('instances', 'wp_api_key_rotated_at')
    op.drop_column('instances', 'wp_api_key_previous')
