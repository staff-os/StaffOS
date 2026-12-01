"""实例新增 is_platform_executor（平台兜底执行器）

Revision ID: 41c19232ff31
Revises: 7eb2346dc798
Create Date: 2026-08-07 16:52:51.675439

存量实例不回填：server_default='false'，升级后没有任何实例是执行器。首启新装的
部署会在初始化向导里自动部署一个；存量部署由管理员在「平台执行器」页手动部署。

唯一索引保证全局至多一个执行器（软删除的不算）：唯一键是布尔列本身，谓词把范围
限定在值为 true 的活行上，于是最多只能有一行。

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '41c19232ff31'
down_revision: Union[str, Sequence[str], None] = '7eb2346dc798'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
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


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('uq_instances_platform_executor', table_name='instances')
    op.drop_column('instances', 'is_platform_executor')
