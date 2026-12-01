"""add instance.agent_avatar_url

Revision ID: d8135a2f5d7f
Revises: 086691df2093
Create Date: 2026-05-26 11:31:36.723368

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'd8135a2f5d7f'
down_revision: Union[str, Sequence[str], None] = '086691df2093'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add nullable agent_avatar_url column to instances."""
    op.add_column(
        'instances',
        sa.Column('agent_avatar_url', sa.String(length=512), nullable=True),
    )


def downgrade() -> None:
    """Drop agent_avatar_url column from instances."""
    op.drop_column('instances', 'agent_avatar_url')
