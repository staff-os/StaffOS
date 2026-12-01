"""recreate node_cards table

Migration 6de220488d5c (remove_topology_tables) dropped node_cards along with
the obsolete hex topology tables (corridor_hexes, human_hexes, hex_connections,
node_type_definitions). However, node_cards is still actively used by the codebase
(NodeCard model, node_card_service, workspace_service, tunnel adapter, security,
channel_transport). This migration recreates the table to fix the
UndefinedTableError at runtime.

Revision ID: 409c78546dc0
Revises: a2ef50a77abf
Create Date: 2026-08-09 11:16:41.819111

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '409c78546dc0'
down_revision: Union[str, Sequence[str], None] = 'a2ef50a77abf'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Recreate node_cards table dropped by 6de220488d5c."""
    op.create_table('node_cards',
        sa.Column('node_type', sa.String(length=64), nullable=False),
        sa.Column('node_id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36), nullable=False),
        sa.Column('hex_q', sa.Integer(), nullable=False),
        sa.Column('hex_r', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('tags', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('metadata', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_node_cards_deleted_at'), 'node_cards', ['deleted_at'], unique=False)
    op.create_index(op.f('ix_node_cards_node_id'), 'node_cards', ['node_id'], unique=False)
    op.create_index(op.f('ix_node_cards_node_type'), 'node_cards', ['node_type'], unique=False)
    op.create_index(op.f('ix_node_cards_workspace_id'), 'node_cards', ['workspace_id'], unique=False)
    op.create_index('uq_node_card_hex_pos', 'node_cards', ['workspace_id', 'hex_q', 'hex_r'], unique=True, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index('uq_node_card_node_workspace', 'node_cards', ['node_id', 'workspace_id'], unique=True, postgresql_where=sa.text('deleted_at IS NULL'))


def downgrade() -> None:
    """Drop node_cards table."""
    op.drop_index('uq_node_card_node_workspace', table_name='node_cards', postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_index('uq_node_card_hex_pos', table_name='node_cards', postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_index(op.f('ix_node_cards_workspace_id'), table_name='node_cards')
    op.drop_index(op.f('ix_node_cards_node_type'), table_name='node_cards')
    op.drop_index(op.f('ix_node_cards_node_id'), table_name='node_cards')
    op.drop_index(op.f('ix_node_cards_deleted_at'), table_name='node_cards')
    op.drop_table('node_cards')
