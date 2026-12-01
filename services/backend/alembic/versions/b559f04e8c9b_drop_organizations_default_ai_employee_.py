"""drop organizations.default_ai_employee_instance_id

Revision ID: b559f04e8c9b
Revises: c8f70b6954fc
Create Date: 2026-08-04 10:59:14.472046

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b559f04e8c9b'
down_revision: Union[str, Sequence[str], None] = 'c8f70b6954fc'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Drop the default_ai_employee_instance_id column from organizations."""
    op.drop_constraint(
        'fk_organizations_default_ai_employee_instance_id',
        'organizations',
        type_='foreignkey',
    )
    op.drop_column('organizations', 'default_ai_employee_instance_id')


def downgrade() -> None:
    """Restore the default_ai_employee_instance_id column."""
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
