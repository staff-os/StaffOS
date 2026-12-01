"""merge duplicate heads

Revision ID: 5f6385e34fee
Revises: 46ab7a51db7b, 025c79cd9c1a
Create Date: 2026-04-14 16:37:49.228307

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5f6385e34fee'
down_revision: Union[str, Sequence[str], None] = ('46ab7a51db7b', '025c79cd9c1a')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
