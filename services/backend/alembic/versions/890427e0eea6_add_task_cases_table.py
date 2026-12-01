"""add task_cases table

Revision ID: 890427e0eea6
Revises: a04ba2fe5f87
Create Date: 2026-07-31 16:16:44.223729

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '890427e0eea6'
down_revision: Union[str, Sequence[str], None] = 'a04ba2fe5f87'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('task_cases',
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('title', sa.String(length=256), nullable=False),
        sa.Column('objective', sa.Text(), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('steps', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('lessons', sa.Text(), nullable=False),
        sa.Column('tags', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('dispatch_run_id', sa.String(length=36), nullable=True),
        sa.Column('archived_by', sa.String(length=36), nullable=False),
        sa.Column('project_id', sa.String(length=36), nullable=True),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('reference_count', sa.Integer(), nullable=False),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['archived_by'], ['users.id']),
        sa.ForeignKeyConstraint(['dispatch_run_id'], ['dispatch_runs.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id']),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_task_case_org_status', 'task_cases', ['org_id', 'status'],
                     unique=False, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index('ix_task_case_tags', 'task_cases', ['tags'],
                     unique=False, postgresql_using='gin')
    op.create_index(op.f('ix_task_cases_deleted_at'), 'task_cases', ['deleted_at'], unique=False)
    op.create_index(op.f('ix_task_cases_org_id'), 'task_cases', ['org_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_task_cases_org_id'), table_name='task_cases')
    op.drop_index(op.f('ix_task_cases_deleted_at'), table_name='task_cases')
    op.drop_index('ix_task_case_tags', table_name='task_cases', postgresql_using='gin')
    op.drop_index('ix_task_case_org_status', table_name='task_cases',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_table('task_cases')
