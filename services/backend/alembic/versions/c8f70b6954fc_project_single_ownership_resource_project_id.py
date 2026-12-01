"""项目单归属重构：资源直接持有 project_id

Revision ID: c8f70b6954fc
Revises: ec77f3253582
Create Date: 2026-08-03 09:24:26.211899

项目从「叠加在组织之上的可选关联层」改为「组织内的资源隔离边界」：

1. projects 新增 is_default，每组织补建一个默认项目（全组织成员自动可见）
2. instances / knowledge_bases / workbench_sessions 新增 project_id
3. project_resources / project_sessions 的关联数据回填到上述列后删表
   - 只关联一个项目的资源直接归属该项目
   - 关联多个项目的资源归到默认项目并置跨项目共享位
     （instances.agent_visibility='org' / knowledge_bases.visibility='global'），
     它本来就在被多个项目共用
4. 剩余未归属的资源（含 task_cases）回落到所属组织的默认项目；
   org_id 为空的个人实例保持 NULL

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c8f70b6954fc'
down_revision: Union[str, Sequence[str], None] = 'ec77f3253582'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # ── 1. 加列与索引 ────────────────────────────────────
    op.add_column('projects', sa.Column(
        'is_default', sa.Boolean(), server_default=sa.text('false'), nullable=False,
    ))
    op.create_index('uq_project_default_per_org', 'projects', ['org_id'],
                    unique=True,
                    postgresql_where=sa.text('is_default = true AND deleted_at IS NULL'))

    op.add_column('instances', sa.Column('project_id', sa.String(length=36), nullable=True))
    op.create_foreign_key('fk_instances_project_id', 'instances', 'projects',
                          ['project_id'], ['id'], ondelete='SET NULL')
    op.create_index(op.f('ix_instances_project_id'), 'instances', ['project_id'], unique=False)

    op.add_column('knowledge_bases', sa.Column('project_id', sa.String(length=36), nullable=True))
    op.create_foreign_key('fk_knowledge_bases_project_id', 'knowledge_bases', 'projects',
                          ['project_id'], ['id'], ondelete='SET NULL')
    op.create_index('ix_knowledge_bases_project', 'knowledge_bases', ['project_id'],
                    unique=False, postgresql_where=sa.text('deleted_at IS NULL'))

    op.add_column('workbench_sessions', sa.Column('project_id', sa.String(length=36), nullable=True))
    op.create_foreign_key('fk_workbench_sessions_project_id', 'workbench_sessions', 'projects',
                          ['project_id'], ['id'], ondelete='SET NULL')
    op.create_index('ix_workbench_session_project', 'workbench_sessions', ['project_id'],
                    unique=False, postgresql_where=sa.text('deleted_at IS NULL'))

    # ── 2. 每个未软删组织补建默认项目 ────────────────────
    # created_by 取该组织最早的 admin membership 用户，无 admin 时退回最早的任意成员；
    # 组织完全没有成员则跳过（无人可归属，也无资源需要落脚）。
    op.execute('''
        INSERT INTO projects (
            id, org_id, title, description, objective, status, is_default,
            created_by, owner_id, created_at, updated_at
        )
        SELECT
            gen_random_uuid()::text, o.id, '默认',
            '组织的默认项目，未指定项目的资源都归属这里', '', 'active', true,
            m.user_id, m.user_id, now(), now()
        FROM organizations o
        JOIN LATERAL (
            SELECT om.user_id
            FROM org_memberships om
            WHERE om.org_id = o.id AND om.deleted_at IS NULL
            ORDER BY (om.role = 'admin') DESC, om.created_at ASC, om.id ASC
            LIMIT 1
        ) m ON true
        WHERE o.deleted_at IS NULL
          AND NOT EXISTS (
            SELECT 1 FROM projects p
            WHERE p.org_id = o.id AND p.is_default = true AND p.deleted_at IS NULL
          )
    ''')

    # ── 3. project_resources 回填 ────────────────────────
    # 3a. 只关联一个项目的实例 → 直接归属该项目
    op.execute('''
        UPDATE instances i
        SET project_id = s.project_id
        FROM (
            SELECT pr.resource_id, MIN(pr.project_id) AS project_id
            FROM project_resources pr
            JOIN projects p ON p.id = pr.project_id AND p.deleted_at IS NULL
            WHERE pr.deleted_at IS NULL AND pr.resource_type = 'instance'
            GROUP BY pr.resource_id
            HAVING COUNT(DISTINCT pr.project_id) = 1
        ) s
        WHERE i.id = s.resource_id AND i.deleted_at IS NULL
    ''')
    # 3b. 关联多个项目的实例 → 默认项目 + 组织共享位
    op.execute('''
        UPDATE instances i
        SET project_id = dp.id, agent_visibility = 'org'
        FROM (
            SELECT pr.resource_id
            FROM project_resources pr
            JOIN projects p ON p.id = pr.project_id AND p.deleted_at IS NULL
            WHERE pr.deleted_at IS NULL AND pr.resource_type = 'instance'
            GROUP BY pr.resource_id
            HAVING COUNT(DISTINCT pr.project_id) > 1
        ) s
        JOIN instances i2 ON i2.id = s.resource_id
        JOIN projects dp ON dp.org_id = i2.org_id
             AND dp.is_default = true AND dp.deleted_at IS NULL
        WHERE i.id = s.resource_id AND i.deleted_at IS NULL
    ''')
    # 3c/3d. 知识库同理
    op.execute('''
        UPDATE knowledge_bases k
        SET project_id = s.project_id
        FROM (
            SELECT pr.resource_id, MIN(pr.project_id) AS project_id
            FROM project_resources pr
            JOIN projects p ON p.id = pr.project_id AND p.deleted_at IS NULL
            WHERE pr.deleted_at IS NULL AND pr.resource_type = 'knowledge_base'
            GROUP BY pr.resource_id
            HAVING COUNT(DISTINCT pr.project_id) = 1
        ) s
        WHERE k.id = s.resource_id AND k.deleted_at IS NULL
    ''')
    op.execute('''
        UPDATE knowledge_bases k
        SET project_id = dp.id, visibility = 'global'
        FROM (
            SELECT pr.resource_id
            FROM project_resources pr
            JOIN projects p ON p.id = pr.project_id AND p.deleted_at IS NULL
            WHERE pr.deleted_at IS NULL AND pr.resource_type = 'knowledge_base'
            GROUP BY pr.resource_id
            HAVING COUNT(DISTINCT pr.project_id) > 1
        ) s
        JOIN knowledge_bases k2 ON k2.id = s.resource_id
        JOIN projects dp ON dp.org_id = k2.org_id
             AND dp.is_default = true AND dp.deleted_at IS NULL
        WHERE k.id = s.resource_id AND k.deleted_at IS NULL
    ''')

    # ── 4. project_sessions 回填 ─────────────────────────
    # 上一版迁移已把会话关联清洗为单归属，这里直接取唯一有效关联。
    op.execute('''
        UPDATE workbench_sessions ws
        SET project_id = ps.project_id
        FROM project_sessions ps
        JOIN projects p ON p.id = ps.project_id AND p.deleted_at IS NULL
        WHERE ws.id = ps.session_id
          AND ps.deleted_at IS NULL
          AND ws.deleted_at IS NULL
    ''')

    # ── 5. 剩余未归属资源回落默认项目 ────────────────────
    # instances.org_id 可为空（个人实例），此处 JOIN 天然跳过，保持 NULL。
    for table in ('instances', 'knowledge_bases', 'task_cases'):
        op.execute(f'''
            UPDATE {table} t
            SET project_id = dp.id
            FROM projects dp
            WHERE t.project_id IS NULL
              AND t.deleted_at IS NULL
              AND dp.org_id = t.org_id
              AND dp.is_default = true
              AND dp.deleted_at IS NULL
        ''')
    # 会话没有 org_id，经 workspace 找组织。
    op.execute('''
        UPDATE workbench_sessions ws
        SET project_id = dp.id
        FROM workspaces w
        JOIN projects dp ON dp.org_id = w.org_id
             AND dp.is_default = true AND dp.deleted_at IS NULL
        WHERE ws.workspace_id = w.id
          AND ws.project_id IS NULL
          AND ws.deleted_at IS NULL
    ''')

    # ── 6. 删除关联表 ────────────────────────────────────
    op.drop_index('ix_project_session_project', table_name='project_sessions',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_index('uq_project_session_session', table_name='project_sessions',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_index(op.f('ix_project_sessions_deleted_at'), table_name='project_sessions')
    op.drop_table('project_sessions')

    op.drop_index(op.f('ix_project_resources_project_id'), table_name='project_resources')
    op.drop_index(op.f('ix_project_resources_deleted_at'), table_name='project_resources')
    op.drop_index('ix_project_resource_type_id', table_name='project_resources',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_index('uq_project_resource', table_name='project_resources',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_table('project_resources')


def downgrade() -> None:
    """Downgrade schema.

    重建两张关联表并把 project_id 回写为关联行；共享位（agent_visibility /
    visibility）的改写与「资源本来就未归属任何项目」的信息不可逆，
    回滚后所有资源都会带上一条指向其当前项目的关联。
    """
    # ── 1. 重建 project_resources ────────────────────────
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
    op.create_index('uq_project_resource', 'project_resources',
                    ['project_id', 'resource_type', 'resource_id'],
                    unique=True, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index('ix_project_resource_type_id', 'project_resources',
                    ['resource_type', 'resource_id'],
                    unique=False, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index(op.f('ix_project_resources_deleted_at'), 'project_resources',
                    ['deleted_at'], unique=False)
    op.create_index(op.f('ix_project_resources_project_id'), 'project_resources',
                    ['project_id'], unique=False)

    # ── 2. 重建 project_sessions ─────────────────────────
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
    op.create_index(op.f('ix_project_sessions_deleted_at'), 'project_sessions',
                    ['deleted_at'], unique=False)
    op.create_index('uq_project_session_session', 'project_sessions', ['session_id'],
                    unique=True, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index('ix_project_session_project', 'project_sessions', ['project_id'],
                    unique=False, postgresql_where=sa.text('deleted_at IS NULL'))

    # ── 3. 回写关联行（added_by 取项目 created_by）────────
    op.execute('''
        INSERT INTO project_resources (
            id, project_id, resource_type, resource_id, added_by, created_at, updated_at
        )
        SELECT gen_random_uuid()::text, i.project_id, 'instance', i.id, p.created_by, now(), now()
        FROM instances i
        JOIN projects p ON p.id = i.project_id
        WHERE i.project_id IS NOT NULL AND i.deleted_at IS NULL
    ''')
    op.execute('''
        INSERT INTO project_resources (
            id, project_id, resource_type, resource_id, added_by, created_at, updated_at
        )
        SELECT gen_random_uuid()::text, k.project_id, 'knowledge_base', k.id, p.created_by, now(), now()
        FROM knowledge_bases k
        JOIN projects p ON p.id = k.project_id
        WHERE k.project_id IS NOT NULL AND k.deleted_at IS NULL
    ''')
    op.execute('''
        INSERT INTO project_sessions (
            id, project_id, session_id, added_by, created_at, updated_at
        )
        SELECT gen_random_uuid()::text, ws.project_id, ws.id, ws.user_id, now(), now()
        FROM workbench_sessions ws
        WHERE ws.project_id IS NOT NULL AND ws.deleted_at IS NULL
    ''')

    # ── 4. 删列与默认项目 ────────────────────────────────
    op.drop_index('ix_workbench_session_project', table_name='workbench_sessions',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_constraint('fk_workbench_sessions_project_id', 'workbench_sessions', type_='foreignkey')
    op.drop_column('workbench_sessions', 'project_id')

    op.drop_index('ix_knowledge_bases_project', table_name='knowledge_bases',
                  postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_constraint('fk_knowledge_bases_project_id', 'knowledge_bases', type_='foreignkey')
    op.drop_column('knowledge_bases', 'project_id')

    op.drop_index(op.f('ix_instances_project_id'), table_name='instances')
    op.drop_constraint('fk_instances_project_id', 'instances', type_='foreignkey')
    op.drop_column('instances', 'project_id')

    op.drop_index('uq_project_default_per_org', table_name='projects',
                  postgresql_where=sa.text('is_default = true AND deleted_at IS NULL'))
    op.drop_column('projects', 'is_default')
