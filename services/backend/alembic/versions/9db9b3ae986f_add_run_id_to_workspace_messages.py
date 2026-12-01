"""add run_id to workspace_messages

Revision ID: 9db9b3ae986f
Revises: d8135a2f5d7f
Create Date: 2026-05-27 21:53:57.568838

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9db9b3ae986f'
down_revision: Union[str, Sequence[str], None] = 'd8135a2f5d7f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'workspace_messages',
        sa.Column('run_id', sa.String(length=36), nullable=True),
    )
    op.create_index(
        op.f('ix_workspace_messages_run_id'),
        'workspace_messages', ['run_id'], unique=False,
    )
    op.create_foreign_key(
        'fk_workspace_messages_run_id_agent_runs',
        'workspace_messages', 'agent_runs',
        ['run_id'], ['id'], ondelete='SET NULL',
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(
        'fk_workspace_messages_run_id_agent_runs',
        'workspace_messages', type_='foreignkey',
    )
    op.drop_index(
        op.f('ix_workspace_messages_run_id'),
        table_name='workspace_messages',
    )
    op.drop_column('workspace_messages', 'run_id')
