"""add knowledge_base_agents table

Revision ID: 750a90f69c3c
Revises: bf3534239400
Create Date: 2026-05-21 10:26:31.508709

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '750a90f69c3c'
down_revision: Union[str, Sequence[str], None] = 'bf3534239400'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'knowledge_base_agents',
        sa.Column('kb_id', sa.String(length=36), nullable=False),
        sa.Column('instance_id', sa.String(length=36), nullable=False),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['instance_id'], ['instances.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['kb_id'], ['knowledge_bases.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_kb_agent_instance_id', 'knowledge_base_agents', ['instance_id'], unique=False)
    op.create_index('ix_kb_agent_kb_id', 'knowledge_base_agents', ['kb_id'], unique=False)
    op.create_index(op.f('ix_knowledge_base_agents_deleted_at'), 'knowledge_base_agents', ['deleted_at'], unique=False)
    op.create_index('uq_kb_agent_active', 'knowledge_base_agents', ['kb_id', 'instance_id'], unique=True, postgresql_where=sa.text('deleted_at IS NULL'))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('uq_kb_agent_active', table_name='knowledge_base_agents', postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_index(op.f('ix_knowledge_base_agents_deleted_at'), table_name='knowledge_base_agents')
    op.drop_index('ix_kb_agent_kb_id', table_name='knowledge_base_agents')
    op.drop_index('ix_kb_agent_instance_id', table_name='knowledge_base_agents')
    op.drop_table('knowledge_base_agents')
