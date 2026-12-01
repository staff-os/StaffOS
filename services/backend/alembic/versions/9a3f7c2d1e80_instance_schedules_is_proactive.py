"""instance_schedules is_proactive

Revision ID: 9a3f7c2d1e80
Revises: 91bc43f82a71
Create Date: 2026-08-14 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '9a3f7c2d1e80'
down_revision: Union[str, Sequence[str], None] = '91bc43f82a71'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'instance_schedules',
        sa.Column('is_proactive', sa.Boolean(), server_default='false', nullable=False),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('instance_schedules', 'is_proactive')
