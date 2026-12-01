"""change agent_runs.goal from varchar(2000) to text

Revision ID: 4e6296591097
Revises: 8676ffb2bdee
Create Date: 2026-08-15 09:45:00.765981

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '4e6296591097'
down_revision: Union[str, Sequence[str], None] = '8676ffb2bdee'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.alter_column('agent_runs', 'goal',
               existing_type=sa.VARCHAR(length=2000),
               type_=sa.Text(),
               existing_nullable=True)


def downgrade() -> None:
    """Downgrade schema."""
    op.alter_column('agent_runs', 'goal',
               existing_type=sa.Text(),
               type_=sa.VARCHAR(length=2000),
               existing_nullable=True)
