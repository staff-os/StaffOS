"""add instance agent_visibility

Revision ID: 26ee390e995b
Revises: 13851697028c
Create Date: 2026-07-28 16:27:07.073233

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '26ee390e995b'
down_revision: Union[str, Sequence[str], None] = '13851697028c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'instances',
        sa.Column(
            'agent_visibility',
            sa.String(length=16),
            server_default='private',
            nullable=False,
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('instances', 'agent_visibility')
