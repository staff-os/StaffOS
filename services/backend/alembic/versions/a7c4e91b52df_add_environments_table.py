"""托管环境 Environment 对象

新增 ``environments`` 表，并在 ``instances`` 与 ``workbench_sessions`` 上各加一列
``environment_id`` 引用它。

两列都可空且 ``ondelete='SET NULL'``：存量行一律为空，部署与建会话路径在为空时
沿用既有逻辑，行为不变。

Revision ID: a7c4e91b52df
Revises: cb251443df3c
Create Date: 2026-09-11

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'a7c4e91b52df'
down_revision: Union[str, Sequence[str], None] = 'cb251443df3c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'environments',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('description', sa.String(length=512), nullable=True),
        sa.Column('config', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('config_hash', sa.String(length=64), nullable=False),
        sa.Column(
            'status', sa.String(length=16),
            server_default='active', nullable=False,
        ),
        sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('org_id', sa.String(length=36), nullable=True),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            'created_at', sa.DateTime(timezone=True),
            server_default=sa.text('now()'), nullable=False,
        ),
        sa.Column(
            'updated_at', sa.DateTime(timezone=True),
            server_default=sa.text('now()'), nullable=False,
        ),
        sa.ForeignKeyConstraint(['created_by'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_environments_deleted_at'),
        'environments', ['deleted_at'], unique=False,
    )
    op.create_index(
        op.f('ix_environments_org_id'),
        'environments', ['org_id'], unique=False,
    )
    op.create_index(
        'ix_environments_status', 'environments', ['status'],
        unique=False, postgresql_where=sa.text('deleted_at IS NULL'),
    )
    # 活跃范围内名称唯一。软删的行不占名字——删掉之后同名可以重建。
    op.create_index(
        'uq_environments_name_active', 'environments', ['name'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )

    op.add_column(
        'instances',
        sa.Column('environment_id', sa.String(length=36), nullable=True),
    )
    op.create_index(
        op.f('ix_instances_environment_id'),
        'instances', ['environment_id'], unique=False,
    )
    op.create_foreign_key(
        'fk_instances_environment_id', 'instances', 'environments',
        ['environment_id'], ['id'], ondelete='SET NULL',
    )

    op.add_column(
        'workbench_sessions',
        sa.Column('environment_id', sa.String(length=36), nullable=True),
    )
    op.create_index(
        op.f('ix_workbench_sessions_environment_id'),
        'workbench_sessions', ['environment_id'], unique=False,
    )
    op.create_foreign_key(
        'fk_workbench_sessions_environment_id',
        'workbench_sessions', 'environments',
        ['environment_id'], ['id'], ondelete='SET NULL',
    )


def downgrade() -> None:
    op.drop_constraint(
        'fk_workbench_sessions_environment_id',
        'workbench_sessions', type_='foreignkey',
    )
    op.drop_index(
        op.f('ix_workbench_sessions_environment_id'),
        table_name='workbench_sessions',
    )
    op.drop_column('workbench_sessions', 'environment_id')

    op.drop_constraint(
        'fk_instances_environment_id', 'instances', type_='foreignkey',
    )
    op.drop_index(
        op.f('ix_instances_environment_id'), table_name='instances',
    )
    op.drop_column('instances', 'environment_id')

    op.drop_index('uq_environments_name_active', table_name='environments')
    op.drop_index('ix_environments_status', table_name='environments')
    op.drop_index(op.f('ix_environments_org_id'), table_name='environments')
    op.drop_index(op.f('ix_environments_deleted_at'), table_name='environments')
    op.drop_table('environments')
