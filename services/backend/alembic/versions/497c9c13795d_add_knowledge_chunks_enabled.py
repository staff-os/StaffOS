"""add knowledge_chunks enabled

Revision ID: 497c9c13795d
Revises: b9a646c25b8e
Create Date: 2026-05-16 13:14:11.597086

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '497c9c13795d'
down_revision: str | Sequence[str] | None = 'b9a646c25b8e'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'knowledge_chunks',
        sa.Column(
            'enabled', sa.Boolean(), server_default='true', nullable=False,
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('knowledge_chunks', 'enabled')
