"""add project related models

Revision ID: 6da6b75b18d0
Revises: 60ee6dfbe901
Create Date: 2026-07-31 15:34:41.461661

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '6da6b75b18d0'
down_revision: Union[str, Sequence[str], None] = '60ee6dfbe901'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Project — 跨会话的项目上下文容器
    op.create_table('projects',
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('title', sa.String(length=256), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('objective', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('owner_id', sa.String(length=36), nullable=True),
        sa.Column('workspace_id', sa.String(length=36), nullable=True),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['created_by'], ['users.id']),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id']),
        sa.ForeignKeyConstraint(['owner_id'], ['users.id']),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_project_org_status', 'projects', ['org_id', 'status'],
                     unique=False, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index('ix_project_owner', 'projects', ['owner_id'],
                     unique=False, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index(op.f('ix_projects_deleted_at'), 'projects', ['deleted_at'], unique=False)
    op.create_index(op.f('ix_projects_org_id'), 'projects', ['org_id'], unique=False)

    # ProjectDecision — 项目决策记录
    op.create_table('project_decisions',
        sa.Column('project_id', sa.String(length=36), nullable=False),
        sa.Column('content', sa.Text(), nullable=False),
        sa.Column('decided_by', sa.String(length=36), nullable=False),
        sa.Column('decided_by_type', sa.String(length=10), nullable=False),
        sa.Column('source_session_id', sa.String(length=36), nullable=True),
        sa.Column('source_message_id', sa.String(length=36), nullable=True),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['source_session_id'], ['workbench_sessions.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_project_decision_project', 'project_decisions', ['project_id'],
                     unique=False, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index(op.f('ix_project_decisions_deleted_at'), 'project_decisions', ['deleted_at'], unique=False)

    # ProjectDeliverable — 项目交付物
    op.create_table('project_deliverables',
        sa.Column('project_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=256), nullable=False),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column('storage_key', sa.String(length=512), nullable=True),
        sa.Column('content', sa.Text(), nullable=True),
        sa.Column('url', sa.String(length=2048), nullable=True),
        sa.Column('source_session_id', sa.String(length=36), nullable=True),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['source_session_id'], ['workbench_sessions.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_project_deliverable_project', 'project_deliverables', ['project_id'],
                     unique=False, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index(op.f('ix_project_deliverables_deleted_at'), 'project_deliverables', ['deleted_at'], unique=False)

    # ProjectSession — 会话与项目的关联（多对多）
    op.create_table('project_sessions',
        sa.Column('project_id', sa.String(length=36), nullable=False),
        sa.Column('session_id', sa.String(length=36), nullable=False),
        sa.Column('added_by', sa.String(length=36), nullable=False),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['added_by'], ['users.id']),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['session_id'], ['workbench_sessions.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_project_session_session', 'project_sessions', ['session_id'],
                     unique=False, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index(op.f('ix_project_sessions_deleted_at'), 'project_sessions', ['deleted_at'], unique=False)
    op.create_index('uq_project_session', 'project_sessions', ['project_id', 'session_id'],
                     unique=True, postgresql_where=sa.text('deleted_at IS NULL'))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('uq_project_session', table_name='project_sessions',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_index(op.f('ix_project_sessions_deleted_at'), table_name='project_sessions')
    op.drop_index('ix_project_session_session', table_name='project_sessions',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_table('project_sessions')

    op.drop_index(op.f('ix_project_deliverables_deleted_at'), table_name='project_deliverables')
    op.drop_index('ix_project_deliverable_project', table_name='project_deliverables',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_table('project_deliverables')

    op.drop_index(op.f('ix_project_decisions_deleted_at'), table_name='project_decisions')
    op.drop_index('ix_project_decision_project', table_name='project_decisions',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_table('project_decisions')

    op.drop_index(op.f('ix_projects_org_id'), table_name='projects')
    op.drop_index(op.f('ix_projects_deleted_at'), table_name='projects')
    op.drop_index('ix_project_owner', table_name='projects',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_index('ix_project_org_status', table_name='projects',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_table('projects')
