"""instance_mcp_servers 新增 headers 字段

Revision ID: 7b3f3f353869
Revises: d148a54f02fe
Create Date: 2026-08-06 11:24:50.586847

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '7b3f3f353869'
down_revision: Union[str, Sequence[str], None] = 'd148a54f02fe'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'instance_mcp_servers',
        sa.Column('headers', postgresql.JSON(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('instance_mcp_servers', 'headers')
