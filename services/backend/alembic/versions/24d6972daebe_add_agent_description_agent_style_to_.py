"""add agent_description/agent_style to instance

Revision ID: 24d6972daebe
Revises: 9db9b3ae986f
Create Date: 2026-06-02 12:28:43.585131

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '24d6972daebe'
down_revision: Union[str, Sequence[str], None] = '9db9b3ae986f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('instances', sa.Column('agent_description', sa.Text(), nullable=True))
    op.add_column('instances', sa.Column('agent_style', sa.String(length=32), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('instances', 'agent_style')
    op.drop_column('instances', 'agent_description')
