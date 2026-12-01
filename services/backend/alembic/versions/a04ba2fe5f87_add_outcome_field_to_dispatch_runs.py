"""add outcome field to dispatch_runs

Revision ID: a04ba2fe5f87
Revises: 6da6b75b18d0
Create Date: 2026-07-31 16:08:53.361284

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'a04ba2fe5f87'
down_revision: Union[str, Sequence[str], None] = '6da6b75b18d0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('dispatch_runs',
                  sa.Column('outcome', postgresql.JSONB(astext_type=sa.Text()),
                            nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('dispatch_runs', 'outcome')
