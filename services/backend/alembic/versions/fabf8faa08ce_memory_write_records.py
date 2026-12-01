"""memory write records

记忆写入审计（``memory_write_records``）+ 记忆只读开关
（``instances.memory_read_only``）。

autogenerate 的输出里还夹着一批与本次无关的假阳性，已剔除：CE 版才有的
``clusters`` 列、pgvector 的 TEXT→VECTOR 类型差异、gene→skill 改名遗留的索引名、
以及 ``knowledge_chunks`` 的 trgm 索引。

Revision ID: fabf8faa08ce
Revises: 56d29f0ebd45
Create Date: 2026-09-02

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'fabf8faa08ce'
down_revision: Union[str, Sequence[str], None] = '56d29f0ebd45'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'memory_write_records',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('instance_id', sa.String(length=36), nullable=False),
        sa.Column('path', sa.String(length=500), nullable=False),
        sa.Column('action', sa.String(length=16), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('size', sa.Integer(), nullable=False),
        sa.Column('actor', sa.String(length=36), nullable=False),
        sa.Column('source', sa.String(length=16), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            'created_at', sa.DateTime(timezone=True),
            server_default=sa.text('now()'), nullable=False,
        ),
        sa.Column(
            'updated_at', sa.DateTime(timezone=True),
            server_default=sa.text('now()'), nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ['instance_id'], ['instances.id'], ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_memory_write_records_deleted_at'),
        'memory_write_records', ['deleted_at'], unique=False,
    )
    op.create_index(
        'ix_memory_write_records_instance_created',
        'memory_write_records', ['instance_id', 'created_at'], unique=False,
    )
    op.create_index(
        op.f('ix_memory_write_records_instance_id'),
        'memory_write_records', ['instance_id'], unique=False,
    )
    op.create_index(
        'ix_memory_write_records_instance_path',
        'memory_write_records', ['instance_id', 'path'], unique=False,
    )

    op.add_column(
        'instances',
        sa.Column(
            'memory_read_only', sa.Boolean(),
            server_default='false', nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column('instances', 'memory_read_only')
    op.drop_index(
        'ix_memory_write_records_instance_path',
        table_name='memory_write_records',
    )
    op.drop_index(
        op.f('ix_memory_write_records_instance_id'),
        table_name='memory_write_records',
    )
    op.drop_index(
        'ix_memory_write_records_instance_created',
        table_name='memory_write_records',
    )
    op.drop_index(
        op.f('ix_memory_write_records_deleted_at'),
        table_name='memory_write_records',
    )
    op.drop_table('memory_write_records')
