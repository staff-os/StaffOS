"""add proactive_enabled to instances

Revision ID: 20571d17dc89
Revises: 9a3f7c2d1e80
Create Date: 2026-08-13 21:49:22.346017

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '20571d17dc89'
down_revision: Union[str, Sequence[str], None] = '9a3f7c2d1e80'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('instances', sa.Column('proactive_enabled', sa.Boolean(), server_default='false', nullable=False))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('instances', 'proactive_enabled')
