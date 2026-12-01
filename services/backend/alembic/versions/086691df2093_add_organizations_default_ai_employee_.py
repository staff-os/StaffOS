"""add organizations.default_ai_employee_instance_id

Revision ID: 086691df2093
Revises: cc2e8d7d8891
Create Date: 2026-05-25 22:57:19.799338

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '086691df2093'
down_revision: Union[str, Sequence[str], None] = 'cc2e8d7d8891'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'organizations',
        sa.Column('default_ai_employee_instance_id', sa.String(length=36), nullable=True),
    )
    op.create_foreign_key(
        'fk_organizations_default_ai_employee_instance_id',
        'organizations', 'instances',
        ['default_ai_employee_instance_id'], ['id'],
        ondelete='SET NULL',
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(
        'fk_organizations_default_ai_employee_instance_id',
        'organizations',
        type_='foreignkey',
    )
    op.drop_column('organizations', 'default_ai_employee_instance_id')
