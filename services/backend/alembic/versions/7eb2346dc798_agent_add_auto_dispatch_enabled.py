"""智能体新增 auto_dispatch_enabled（自动路由准入）

Revision ID: 7eb2346dc798
Revises: 31e9f58a5ea4
Create Date: 2026-08-07 15:43:31.900258

存量实例不回填：server_default='false' 即「默认关闭」，升级后所有已有智能体
一并退出自动路由，由管理员按需逐个开启。

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '7eb2346dc798'
down_revision: Union[str, Sequence[str], None] = '31e9f58a5ea4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'instances',
        sa.Column(
            'auto_dispatch_enabled',
            sa.Boolean(),
            server_default='false',
            nullable=False,
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('instances', 'auto_dispatch_enabled')
