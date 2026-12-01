"""memory consolidations

Revision ID: c8d3f19b0a47
Revises: b7e41d0c9a52
Create Date: 2026-09-05 17:40:00.000000

记忆整理作业（对位 Managed Agents 的 Dreams）：整理产出存成一份**提案**，
采纳之前源记忆文件一个字不动。

手写而不是 autogenerate：仓库里的 model 与库结构本来就有一批既有漂移（删表、
删列、索引改名），跟着自动生成落地会直接删掉线上数据。这里只建本次要的表。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'c8d3f19b0a47'
down_revision: Union[str, Sequence[str], None] = 'b7e41d0c9a52'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'memory_consolidations',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('instance_id', sa.String(length=36), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('instructions', sa.Text(), nullable=False),
        sa.Column('actor', sa.String(length=36), nullable=False),
        sa.Column('source_manifest', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('output', sa.Text(), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('adopted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('adopted_path', sa.String(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['instance_id'], ['instances.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'ix_memory_consolidations_instance_created',
        'memory_consolidations', ['instance_id', 'created_at'],
    )
    op.create_index(
        op.f('ix_memory_consolidations_instance_id'),
        'memory_consolidations', ['instance_id'],
    )
    op.create_index(
        op.f('ix_memory_consolidations_deleted_at'),
        'memory_consolidations', ['deleted_at'],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_memory_consolidations_deleted_at'),
                  table_name='memory_consolidations')
    op.drop_index(op.f('ix_memory_consolidations_instance_id'),
                  table_name='memory_consolidations')
    op.drop_index('ix_memory_consolidations_instance_created',
                  table_name='memory_consolidations')
    op.drop_table('memory_consolidations')
