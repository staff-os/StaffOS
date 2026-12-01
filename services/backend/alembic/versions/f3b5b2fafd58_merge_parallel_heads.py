"""merge parallel heads

Revision ID: f3b5b2fafd58
Revises: 6ad83d4ae3d5, ca2994eb1238
Create Date: 2026-05-24 12:18:58.910436

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f3b5b2fafd58'
down_revision: Union[str, Sequence[str], None] = ('6ad83d4ae3d5', 'ca2994eb1238')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
