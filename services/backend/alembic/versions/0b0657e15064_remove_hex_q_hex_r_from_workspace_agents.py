"""remove hex_q hex_r from workspace_agents

Removes topology hex position columns from workspace_agents table.

Revision ID: 0b0657e15064
Revises: e147b3164a13
Create Date: 2026-08-06 18:39:40.601462

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0b0657e15064'
down_revision: Union[str, Sequence[str], None] = 'e147b3164a13'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Drop hex_q and hex_r columns from workspace_agents."""
    op.drop_column('workspace_agents', 'hex_q')
    op.drop_column('workspace_agents', 'hex_r')


def downgrade() -> None:
    """Restore hex_q and hex_r columns."""
    op.add_column('workspace_agents', sa.Column('hex_q', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('workspace_agents', sa.Column('hex_r', sa.Integer(), nullable=False, server_default='0'))
