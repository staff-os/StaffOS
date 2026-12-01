"""add_sop_tables

Revision ID: a13aa25a68bb
Revises: 4e6296591097
Create Date: 2026-08-15 21:00:34.940241

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'a13aa25a68bb'
down_revision: Union[str, Sequence[str], None] = '4e6296591097'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('sops',
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('slug', sa.String(length=128), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('org_id', sa.String(length=36), nullable=True),
        sa.Column('created_by', sa.String(length=36), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('version', sa.String(length=64), nullable=False),
        sa.Column('compiled_skill_id', sa.String(length=36), nullable=True),
        sa.Column('trigger_intents', sa.Text(), nullable=True),
        sa.Column('goal', sa.Text(), nullable=True),
        sa.Column('required_info', sa.Text(), nullable=True),
        sa.Column('start_node_id', sa.String(length=64), nullable=True),
        sa.Column('terminal_node_ids', sa.Text(), nullable=True),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['compiled_skill_id'], ['skills.id'], ),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], ),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_sops_deleted_at'), 'sops', ['deleted_at'], unique=False)
    op.create_index('uq_sops_slug_org_active', 'sops', ['slug', 'org_id'], unique=True, postgresql_where='deleted_at IS NULL')

    op.create_table('sop_edges',
        sa.Column('sop_id', sa.String(length=36), nullable=False),
        sa.Column('source_node_id', sa.String(length=64), nullable=False),
        sa.Column('next_node_id', sa.String(length=64), nullable=False),
        sa.Column('condition', sa.Text(), nullable=True),
        sa.Column('priority', sa.Integer(), nullable=False),
        sa.Column('label', sa.String(length=128), nullable=True),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['sop_id'], ['sops.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_sop_edges_deleted_at'), 'sop_edges', ['deleted_at'], unique=False)
    op.create_index('ix_sop_edges_sop_id', 'sop_edges', ['sop_id'], unique=False)

    op.create_table('sop_nodes',
        sa.Column('sop_id', sa.String(length=36), nullable=False),
        sa.Column('node_id', sa.String(length=64), nullable=False),
        sa.Column('type', sa.String(length=32), nullable=False),
        sa.Column('name', sa.String(length=256), nullable=False),
        sa.Column('instruction', sa.Text(), nullable=True),
        sa.Column('optional', sa.Boolean(), nullable=False),
        sa.Column('condition', sa.Text(), nullable=True),
        sa.Column('expected_user_info', sa.Text(), nullable=True),
        sa.Column('allowed_actions', sa.Text(), nullable=True),
        sa.Column('knowledge_scope', sa.Text(), nullable=True),
        sa.Column('retry_policy', sa.Text(), nullable=True),
        sa.Column('metadata', sa.Text(), nullable=True),
        sa.Column('sort_order', sa.Integer(), nullable=False),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['sop_id'], ['sops.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_sop_nodes_deleted_at'), 'sop_nodes', ['deleted_at'], unique=False)
    op.create_index('ix_sop_nodes_sop_id', 'sop_nodes', ['sop_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_sop_nodes_sop_id', table_name='sop_nodes')
    op.drop_index(op.f('ix_sop_nodes_deleted_at'), table_name='sop_nodes')
    op.drop_table('sop_nodes')

    op.drop_index('ix_sop_edges_sop_id', table_name='sop_edges')
    op.drop_index(op.f('ix_sop_edges_deleted_at'), table_name='sop_edges')
    op.drop_table('sop_edges')

    op.drop_index('uq_sops_slug_org_active', table_name='sops', postgresql_where='deleted_at IS NULL')
    op.drop_index(op.f('ix_sops_deleted_at'), table_name='sops')
    op.drop_table('sops')
