"""外部 API 幂等键

自动生成的 diff 里夹着一堆与本次无关的历史漂移（gene→skill 改名遗留的索引名、
trgm 索引等），已剔除，只留新表。

Revision ID: 38dd5814999d
Revises: a7c4e91b52df
Create Date: 2026-09-11 11:24:52.075724

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '38dd5814999d'
down_revision: Union[str, Sequence[str], None] = 'a7c4e91b52df'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'external_idempotency_keys',
        sa.Column('api_key_id', sa.String(length=36), nullable=False),
        sa.Column('external_user', sa.String(length=128), nullable=False),
        sa.Column('key_hash', sa.String(length=64), nullable=False),
        sa.Column('request_hash', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=True),
        sa.Column('session_id', sa.String(length=36), nullable=True),
        sa.Column('message_id', sa.String(length=36), nullable=True),
        sa.Column('answer', sa.Text(), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('id', sa.String(length=36), nullable=False),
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
            ['api_key_id'], ['instance_api_keys.id'], ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_external_idempotency_keys_api_key_id'),
        'external_idempotency_keys', ['api_key_id'], unique=False,
    )
    op.create_index(
        op.f('ix_external_idempotency_keys_deleted_at'),
        'external_idempotency_keys', ['deleted_at'], unique=False,
    )
    # 部分唯一索引：释放走软删，完整唯一索引会让释放过的键再也用不了。
    op.create_index(
        'uq_external_idempotency_active', 'external_idempotency_keys',
        ['api_key_id', 'external_user', 'key_hash'], unique=True,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )


def downgrade() -> None:
    op.drop_index(
        'uq_external_idempotency_active',
        table_name='external_idempotency_keys',
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.drop_index(
        op.f('ix_external_idempotency_keys_deleted_at'),
        table_name='external_idempotency_keys',
    )
    op.drop_index(
        op.f('ix_external_idempotency_keys_api_key_id'),
        table_name='external_idempotency_keys',
    )
    op.drop_table('external_idempotency_keys')
