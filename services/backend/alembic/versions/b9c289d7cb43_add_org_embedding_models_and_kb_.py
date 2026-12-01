"""add_org_embedding_models_and_kb_embedding_dim

新增 org_embedding_models 表（组织级 embedding 模型注册表），
并为 knowledge_bases 增加 embedding_dim 列（记录该 KB 入库使用的向量维度）。

Revision ID: b9c289d7cb43
Revises: 9b2c3d4e5f6a
Create Date: 2026-05-15 18:55:27.018119

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'b9c289d7cb43'
down_revision: Union[str, Sequence[str], None] = '9b2c3d4e5f6a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'org_embedding_models',
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('model', sa.String(length=128), nullable=False),
        sa.Column('base_url', sa.String(length=512), nullable=True),
        sa.Column('api_key', sa.Text(), nullable=False),
        sa.Column('dimension', sa.Integer(), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False),
        sa.Column('skip_ssl_verify', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], ),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id'], ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_org_embedding_models_deleted_at'),
        'org_embedding_models', ['deleted_at'], unique=False,
    )
    op.create_index(
        'ix_org_embedding_models_org_id',
        'org_embedding_models', ['org_id'], unique=False,
    )
    op.create_index(
        'uq_org_embedding_models_org_name',
        'org_embedding_models', ['org_id', 'name'], unique=True,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.add_column(
        'knowledge_bases',
        sa.Column('embedding_dim', sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('knowledge_bases', 'embedding_dim')
    op.drop_index(
        'uq_org_embedding_models_org_name', table_name='org_embedding_models',
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.drop_index('ix_org_embedding_models_org_id', table_name='org_embedding_models')
    op.drop_index(
        op.f('ix_org_embedding_models_deleted_at'),
        table_name='org_embedding_models',
    )
    op.drop_table('org_embedding_models')
