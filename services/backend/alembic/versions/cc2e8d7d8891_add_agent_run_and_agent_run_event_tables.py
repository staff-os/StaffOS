"""add agent_run and agent_run_event tables

Revision ID: cc2e8d7d8891
Revises: f3b5b2fafd58
Create Date: 2026-05-25 15:09:02.908696

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'cc2e8d7d8891'
down_revision: Union[str, Sequence[str], None] = 'f3b5b2fafd58'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'agent_runs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('session_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('instance_id', sa.String(length=36), nullable=True),
        sa.Column('goal', sa.String(length=2000), nullable=True),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('model', sa.String(length=100), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_event_id', sa.BigInteger(), nullable=False),
        sa.Column('usage_input_tokens', sa.Integer(), nullable=False),
        sa.Column('usage_output_tokens', sa.Integer(), nullable=False),
        sa.Column('usage_cached_tokens', sa.Integer(), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['session_id'], ['workbench_sessions.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'idx_agent_runs_session_active', 'agent_runs', ['session_id'],
        unique=False, postgresql_where='deleted_at IS NULL',
    )
    op.create_index(
        op.f('ix_agent_runs_session_id'), 'agent_runs', ['session_id'], unique=False,
    )

    op.create_table(
        'agent_run_events',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('event_id', sa.BigInteger(), nullable=False),
        sa.Column('type', sa.String(length=40), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['run_id'], ['agent_runs.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('run_id', 'event_id', name='uq_agent_run_events_run_event'),
    )
    op.create_index(
        'idx_agent_run_events_run_since', 'agent_run_events', ['run_id', 'event_id'], unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('idx_agent_run_events_run_since', table_name='agent_run_events')
    op.drop_table('agent_run_events')
    op.drop_index(op.f('ix_agent_runs_session_id'), table_name='agent_runs')
    op.drop_index(
        'idx_agent_runs_session_active', table_name='agent_runs',
        postgresql_where='deleted_at IS NULL',
    )
    op.drop_table('agent_runs')
