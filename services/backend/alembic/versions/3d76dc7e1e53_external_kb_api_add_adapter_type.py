"""外部知识库API新增adapter_type字段

Revision ID: 3d76dc7e1e53
Revises: dc82c5314565
Create Date: 2026-07-09 17:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '3d76dc7e1e53'
down_revision: Union[str, Sequence[str], None] = 'dc82c5314565'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'external_knowledge_apis',
        sa.Column(
            'adapter_type',
            sa.String(32),
            nullable=False,
            server_default='external_api',
        ),
    )


def downgrade() -> None:
    op.drop_column('external_knowledge_apis', 'adapter_type')
