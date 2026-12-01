"""知识库文档级分段配置

Revision ID: afbd2a2a57d7
Revises: 497c9c13795d
Create Date: 2026-05-16 22:08:10.935992

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'afbd2a2a57d7'
down_revision: str | Sequence[str] | None = '497c9c13795d'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'knowledge_documents',
        sa.Column('settings', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('knowledge_documents', 'settings')
