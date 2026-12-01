"""add instance_id to workbench_sessions

Revision ID: 6ad83d4ae3d5
Revises: ef34a199b513
Create Date: 2026-05-22 20:39:24.762046

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '6ad83d4ae3d5'
down_revision: str | Sequence[str] | None = 'ef34a199b513'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('workbench_sessions', sa.Column('instance_id', sa.String(length=36), nullable=True))
    op.create_index(op.f('ix_workbench_sessions_instance_id'), 'workbench_sessions', ['instance_id'], unique=False)
    op.create_foreign_key(
        'fk_workbench_sessions_instance_id', 'workbench_sessions', 'instances',
        ['instance_id'], ['id'],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('fk_workbench_sessions_instance_id', 'workbench_sessions', type_='foreignkey')
    op.drop_index(op.f('ix_workbench_sessions_instance_id'), table_name='workbench_sessions')
    op.drop_column('workbench_sessions', 'instance_id')
