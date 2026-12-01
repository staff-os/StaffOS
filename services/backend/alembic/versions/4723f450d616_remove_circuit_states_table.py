"""remove circuit_states table

Circuit breaker state has been moved from DB persistence to in-process memory.
The CircuitState model is deleted; circuit_breaker.py now uses an in-memory dict.

Revision ID: 4723f450d616
Revises: 7b3f3f353869
Create Date: 2026-08-06 16:45:10.217207

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '4723f450d616'
down_revision: Union[str, Sequence[str], None] = '7b3f3f353869'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Drop circuit_states table — circuit breaker is now in-memory."""
    op.drop_index('uq_circuit_state_node_workspace', table_name='circuit_states')
    op.drop_index('ix_circuit_states_node_id', table_name='circuit_states')
    op.drop_index('ix_circuit_states_workspace_id', table_name='circuit_states')
    op.drop_table('circuit_states')


def downgrade() -> None:
    """Recreate circuit_states table."""
    op.create_table(
        'circuit_states',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('node_id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36), nullable=False),
        sa.Column('state', sa.String(length=16), nullable=False),
        sa.Column('failure_count', sa.Integer(), nullable=False),
        sa.Column('success_count', sa.Integer(), nullable=False),
        sa.Column('last_failure_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_success_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('opened_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('half_open_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_circuit_states_node_id', 'circuit_states', ['node_id'])
    op.create_index('ix_circuit_states_workspace_id', 'circuit_states', ['workspace_id'])
    op.create_index(
        'uq_circuit_state_node_workspace',
        'circuit_states',
        ['node_id', 'workspace_id'],
        unique=True,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
