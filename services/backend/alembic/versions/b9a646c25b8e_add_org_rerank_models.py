"""add org_rerank_models

Revision ID: b9a646c25b8e
Revises: 150b4769a699
Create Date: 2026-05-16 12:20:08.874487

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'b9a646c25b8e'
down_revision: str | Sequence[str] | None = '150b4769a699'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'org_rerank_models',
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('model', sa.String(length=128), nullable=False),
        sa.Column('base_url', sa.String(length=512), nullable=True),
        sa.Column('api_key', sa.Text(), nullable=False),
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
    op.create_index(op.f('ix_org_rerank_models_deleted_at'), 'org_rerank_models', ['deleted_at'], unique=False)
    op.create_index('ix_org_rerank_models_org_id', 'org_rerank_models', ['org_id'], unique=False)
    op.create_index(
        'uq_org_rerank_models_org_name', 'org_rerank_models', ['org_id', 'name'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('uq_org_rerank_models_org_name', table_name='org_rerank_models', postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_index('ix_org_rerank_models_org_id', table_name='org_rerank_models')
    op.drop_index(op.f('ix_org_rerank_models_deleted_at'), table_name='org_rerank_models')
    op.drop_table('org_rerank_models')
