"""merge_heads

Revision ID: 46ab7a51db7b
Revises: f2a8c1d4e5b6, dcd8e2e3e6ad
Create Date: 2026-04-08 18:54:24.499788

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '46ab7a51db7b'
down_revision: Union[str, Sequence[str], None] = ('f2a8c1d4e5b6', 'dcd8e2e3e6ad')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
