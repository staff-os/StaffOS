"""merge_heads_1ce8a_and_8860e

Revision ID: 31e9f58a5ea4
Revises: 1ce8a6b3edc0, 8860ee896ec4
Create Date: 2026-08-07 11:27:49.245966

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '31e9f58a5ea4'
down_revision: Union[str, Sequence[str], None] = ('1ce8a6b3edc0', '8860ee896ec4')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
