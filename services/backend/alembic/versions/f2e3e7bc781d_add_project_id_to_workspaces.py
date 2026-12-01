"""add project_id to workspaces

Revision ID: f2e3e7bc781d
Revises: b559f04e8c9b
Create Date: 2026-08-04 14:52:46.162378

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'f2e3e7bc781d'
down_revision: Union[str, Sequence[str], None] = 'b559f04e8c9b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('workspaces', sa.Column('project_id', sa.String(length=36), nullable=True))
    op.create_index(op.f('ix_workspaces_project_id'), 'workspaces', ['project_id'], unique=False)
    op.create_foreign_key('fk_workspaces_project_id', 'workspaces', 'projects', ['project_id'], ['id'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('fk_workspaces_project_id', 'workspaces', type_='foreignkey')
    op.drop_index(op.f('ix_workspaces_project_id'), table_name='workspaces')
    op.drop_column('workspaces', 'project_id')
