"""merge_heads_37fad_and_409c7

Revision ID: 064f36cecb73
Revises: 37fad0bfb282, 409c78546dc0
Create Date: 2026-08-10 09:28:55.310713

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '064f36cecb73'
down_revision: Union[str, Sequence[str], None] = ('37fad0bfb282', '409c78546dc0')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
