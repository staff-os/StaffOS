"""Retire obsolete workspace tables

Drops corridor_hexes, human_hexes, hex_connections, node_cards, node_type_definitions.

Revision ID: 6de220488d5c
Revises: 4723f450d616
Create Date: 2026-08-06 17:01:00.290464

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '6de220488d5c'
down_revision: Union[str, Sequence[str], None] = '4723f450d616'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """删除旧工作区表。"""
    # hex_connections
    op.drop_index('uq_hex_connection_pair', table_name='hex_connections')
    op.drop_index('ix_hex_connections_workspace_id', table_name='hex_connections')
    op.drop_table('hex_connections')

    # corridor_hexes
    op.drop_index('uq_corridor_hex_pos', table_name='corridor_hexes')
    op.drop_index('ix_corridor_hexes_workspace_id', table_name='corridor_hexes')
    op.drop_table('corridor_hexes')

    # human_hexes
    op.drop_index('uq_human_hex_pos', table_name='human_hexes')
    op.drop_index('ix_human_hexes_workspace_id', table_name='human_hexes')
    op.drop_index('ix_human_hexes_user_id', table_name='human_hexes')
    op.drop_table('human_hexes')

    # node_cards
    op.drop_index('uq_node_card_node_workspace', table_name='node_cards')
    op.drop_index('uq_node_card_hex_pos', table_name='node_cards')
    op.drop_index('ix_node_cards_node_type', table_name='node_cards')
    op.drop_index('ix_node_cards_node_id', table_name='node_cards')
    op.drop_index('ix_node_cards_workspace_id', table_name='node_cards')
    op.drop_table('node_cards')

    # node_type_definitions
    op.drop_index('uq_node_type_definitions_type_id', table_name='node_type_definitions')
    op.drop_table('node_type_definitions')


def downgrade() -> None:
    """恢复旧工作区表。"""
    # node_type_definitions
    op.create_table(
        'node_type_definitions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('type_id', sa.String(length=64), nullable=False),
        sa.Column('routing_role', sa.String(length=32), nullable=False),
        sa.Column('transport', sa.String(length=64), nullable=True),
        sa.Column('card_schema', sa.dialects.postgresql.JSONB(), nullable=True),
        sa.Column('hooks', sa.dialects.postgresql.JSONB(), nullable=True),
        sa.Column('propagates', sa.Boolean(), nullable=False),
        sa.Column('consumes', sa.Boolean(), nullable=False),
        sa.Column('is_addressable', sa.Boolean(), nullable=False),
        sa.Column('can_originate', sa.Boolean(), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'uq_node_type_definitions_type_id', 'node_type_definitions', ['type_id'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )

    # node_cards
    op.create_table(
        'node_cards',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('node_type', sa.String(length=64), nullable=False),
        sa.Column('node_id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36),
                  sa.ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False),
        sa.Column('hex_q', sa.Integer(), nullable=False),
        sa.Column('hex_r', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('tags', sa.dialects.postgresql.JSONB(), nullable=True),
        sa.Column('metadata', sa.dialects.postgresql.JSONB(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_node_cards_node_type', 'node_cards', ['node_type'])
    op.create_index('ix_node_cards_node_id', 'node_cards', ['node_id'])
    op.create_index('ix_node_cards_workspace_id', 'node_cards', ['workspace_id'])
    op.create_index(
        'uq_node_card_node_workspace', 'node_cards', ['node_id', 'workspace_id'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.create_index(
        'uq_node_card_hex_pos', 'node_cards', ['workspace_id', 'hex_q', 'hex_r'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )

    # human_hexes
    op.create_table(
        'human_hexes',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36),
                  sa.ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False),
        sa.Column('user_id', sa.String(length=36),
                  sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('hex_q', sa.Integer(), nullable=False),
        sa.Column('hex_r', sa.Integer(), nullable=False),
        sa.Column('display_name', sa.String(length=100), nullable=True),
        sa.Column('display_color', sa.String(length=20), nullable=False),
        sa.Column('channel_type', sa.String(length=20), nullable=True),
        sa.Column('channel_config', sa.JSON(), nullable=True),
        sa.Column('created_by', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_human_hexes_workspace_id', 'human_hexes', ['workspace_id'])
    op.create_index('ix_human_hexes_user_id', 'human_hexes', ['user_id'])
    op.create_index(
        'uq_human_hex_pos', 'human_hexes', ['workspace_id', 'hex_q', 'hex_r'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )

    # corridor_hexes
    op.create_table(
        'corridor_hexes',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36),
                  sa.ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False),
        sa.Column('hex_q', sa.Integer(), nullable=False),
        sa.Column('hex_r', sa.Integer(), nullable=False),
        sa.Column('display_name', sa.String(length=100), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_corridor_hexes_workspace_id', 'corridor_hexes', ['workspace_id'])
    op.create_index(
        'uq_corridor_hex_pos', 'corridor_hexes', ['workspace_id', 'hex_q', 'hex_r'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )

    # hex_connections
    op.create_table(
        'hex_connections',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36),
                  sa.ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False),
        sa.Column('hex_a_q', sa.Integer(), nullable=False),
        sa.Column('hex_a_r', sa.Integer(), nullable=False),
        sa.Column('hex_b_q', sa.Integer(), nullable=False),
        sa.Column('hex_b_r', sa.Integer(), nullable=False),
        sa.Column('direction', sa.String(length=10), nullable=False),
        sa.Column('auto_created', sa.Boolean(), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_hex_connections_workspace_id', 'hex_connections', ['workspace_id'])
    op.create_index(
        'uq_hex_connection_pair', 'hex_connections',
        ['workspace_id', 'hex_a_q', 'hex_a_r', 'hex_b_q', 'hex_b_r'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )
