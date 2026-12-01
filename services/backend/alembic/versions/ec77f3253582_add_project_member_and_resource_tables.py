"""add project member and project resource tables

Revision ID: ec77f3253582
Revises: 890427e0eea6
Create Date: 2026-08-02 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'ec77f3253582'
down_revision: Union[str, Sequence[str], None] = '890427e0eea6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # ProjectMember — 项目成员与角色（软删除 + Partial Unique）
    op.create_table('project_members',
        sa.Column('project_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('uq_project_member', 'project_members', ['project_id', 'user_id'],
                     unique=True, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index('ix_project_member_user', 'project_members', ['user_id'],
                     unique=False, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index(op.f('ix_project_members_deleted_at'), 'project_members', ['deleted_at'], unique=False)
    op.create_index(op.f('ix_project_members_project_id'), 'project_members', ['project_id'], unique=False)

    # ProjectResource — 项目与共享资源的关联（实例/知识库）
    op.create_table('project_resources',
        sa.Column('project_id', sa.String(length=36), nullable=False),
        sa.Column('resource_type', sa.String(length=20), nullable=False),
        sa.Column('resource_id', sa.String(length=36), nullable=False),
        sa.Column('added_by', sa.String(length=36), nullable=False),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['added_by'], ['users.id']),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('uq_project_resource', 'project_resources', ['project_id', 'resource_type', 'resource_id'],
                     unique=True, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index('ix_project_resource_type_id', 'project_resources', ['resource_type', 'resource_id'],
                     unique=False, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index(op.f('ix_project_resources_deleted_at'), 'project_resources', ['deleted_at'], unique=False)
    op.create_index(op.f('ix_project_resources_project_id'), 'project_resources', ['project_id'], unique=False)

    # ProjectSession 单归属：先清洗重复关联（每组保留 created_at/id 最早一条，其余软删），
    # 再删除旧唯一索引并建立 session 级唯一索引。
    op.execute('''
        UPDATE project_sessions ps
        SET deleted_at = now()
        WHERE ps.deleted_at IS NULL
          AND ps.id IN (
            SELECT ps2.id
            FROM project_sessions ps2
            WHERE ps2.deleted_at IS NULL
              AND ps2.session_id IN (
                SELECT session_id FROM project_sessions
                WHERE deleted_at IS NULL
                GROUP BY session_id HAVING COUNT(*) > 1
              )
              AND ps2.id != (
                SELECT id FROM project_sessions
                WHERE session_id = ps2.session_id AND deleted_at IS NULL
                ORDER BY created_at ASC, id ASC
                LIMIT 1
              )
          )
    ''')
    op.drop_index('uq_project_session', table_name='project_sessions')
    op.drop_index('ix_project_session_session', table_name='project_sessions')
    op.create_index('uq_project_session_session', 'project_sessions', ['session_id'],
                     unique=True, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index('ix_project_session_project', 'project_sessions', ['project_id'],
                     unique=False, postgresql_where=sa.text('deleted_at IS NULL'))


def downgrade() -> None:
    """Downgrade schema. 注：重复关联的数据清洗不可逆（软删行保持软删）。"""
    op.drop_index('ix_project_session_project', table_name='project_sessions',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_index('uq_project_session_session', table_name='project_sessions',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index('ix_project_session_session', 'project_sessions', ['session_id'],
                     unique=False, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index('uq_project_session', 'project_sessions', ['project_id', 'session_id'],
                     unique=True, postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_index(op.f('ix_project_resources_project_id'), table_name='project_resources')
    op.drop_index(op.f('ix_project_resources_deleted_at'), table_name='project_resources')
    op.drop_index('ix_project_resource_type_id', table_name='project_resources',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_index('uq_project_resource', table_name='project_resources',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_table('project_resources')
    op.drop_index(op.f('ix_project_members_project_id'), table_name='project_members')
    op.drop_index(op.f('ix_project_members_deleted_at'), table_name='project_members')
    op.drop_index('ix_project_member_user', table_name='project_members',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_index('uq_project_member', table_name='project_members',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_table('project_members')
