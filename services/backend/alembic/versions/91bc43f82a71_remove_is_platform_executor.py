"""移除平台执行器 is_platform_executor 字段

Revision ID: 91bc43f82a71
Revises: 544b5501d2e0
Create Date: 2026-08-13 09:35:35.467904

平台执行器的容器化已移除，该字段不再有消费者。存量实例如有
is_platform_executor=True 的记录，升级后变为普通实例（可手动删除）。

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '91bc43f82a71'
down_revision: Union[str, Sequence[str], None] = '544b5501d2e0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_index('uq_instances_platform_executor', table_name='instances')
    op.drop_column('instances', 'is_platform_executor')


def downgrade() -> None:
    """Downgrade schema."""
    op.add_column(
        'instances',
        sa.Column(
            'is_platform_executor',
            sa.Boolean(),
            server_default='false',
            nullable=False,
        ),
    )
    op.create_index(
        'uq_instances_platform_executor',
        'instances',
        ['is_platform_executor'],
        unique=True,
        postgresql_where=sa.text('is_platform_executor AND deleted_at IS NULL'),
    )
