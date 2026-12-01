"""add is_default and default_model to org_llm_keys

Revision ID: 8860ee896ec4
Revises: 0b0657e15064
Create Date: 2026-08-07 10:37:39.397266

组织默认模型：is_default 标记落在哪个 provider 上，default_model 记具体模型 id。
组织内至多一条默认，用 Partial Unique Index 约束。

注：autogenerate 同时报出了一批与本次无关的库表漂移（pgvector 类型、已下线的
performance_snapshots / topology_audit_logs 等），已剔除，本迁移只动 org_llm_keys。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '8860ee896ec4'
down_revision: Union[str, Sequence[str], None] = '0b0657e15064'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('org_llm_keys', sa.Column('is_default', sa.Boolean(), server_default='false', nullable=False))
    op.add_column('org_llm_keys', sa.Column('default_model', sa.String(length=128), nullable=True))
    op.create_index(
        'uq_org_llm_keys_default', 'org_llm_keys', ['org_id'], unique=True,
        postgresql_where=sa.text('is_default = true AND deleted_at IS NULL'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        'uq_org_llm_keys_default', table_name='org_llm_keys',
        postgresql_where=sa.text('is_default = true AND deleted_at IS NULL'),
    )
    op.drop_column('org_llm_keys', 'default_model')
    op.drop_column('org_llm_keys', 'is_default')
