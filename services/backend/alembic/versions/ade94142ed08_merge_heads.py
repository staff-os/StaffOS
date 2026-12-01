"""merge_heads

Revision ID: ade94142ed08
Revises: b9f5520c1ffb, ca77863e10c0
Create Date: 2026-04-27 16:17:28.239113

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'ade94142ed08'
down_revision: Union[str, Sequence[str], None] = ('b9f5520c1ffb', 'ca77863e10c0')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
