"""knowledge_base_visibility_refactor

把 KB 从「单一工作区强绑定 + ACL 三态」改为「组织级 + visibility 三态 + M2M 工作区」。
数据映射：
- default_acl_mode='workspace' → visibility='workspaces'，并把旧 workspace_id 写入 M2M 表
- default_acl_mode='tenant'    → visibility='global'
- default_acl_mode='private'   → visibility='private'

Revision ID: 8a1b2c3d4e5f
Revises: 7e9a3c2b1d4f
Create Date: 2026-05-14 16:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '8a1b2c3d4e5f'
down_revision: Union[str, Sequence[str], None] = '7e9a3c2b1d4f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── 1. 新建 M2M 关联表 ────────────────────────────────────
    op.create_table(
        'knowledge_base_workspaces',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column(
            'kb_id', sa.String(length=36),
            sa.ForeignKey('knowledge_bases.id', ondelete='CASCADE'),
            nullable=False,
        ),
        sa.Column(
            'workspace_id', sa.String(length=36),
            sa.ForeignKey('workspaces.id', ondelete='CASCADE'),
            nullable=False,
        ),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_kb_workspace_kb_id', 'knowledge_base_workspaces', ['kb_id'])
    op.create_index('ix_kb_workspace_workspace_id', 'knowledge_base_workspaces', ['workspace_id'])
    op.create_index('ix_kb_workspace_deleted_at', 'knowledge_base_workspaces', ['deleted_at'])
    op.create_index(
        'uq_kb_workspace_active', 'knowledge_base_workspaces',
        ['kb_id', 'workspace_id'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )

    # ── 2. 新增 visibility 列 + 回填 ──────────────────────────
    op.add_column(
        'knowledge_bases',
        sa.Column('visibility', sa.String(length=16), nullable=False, server_default='private'),
    )
    op.execute(
        "UPDATE knowledge_bases SET visibility = CASE "
        "  WHEN default_acl_mode = 'workspace' THEN 'workspaces' "
        "  WHEN default_acl_mode = 'tenant'    THEN 'global' "
        "  ELSE 'private' END"
    )
    op.create_index('ix_knowledge_bases_visibility', 'knowledge_bases', ['visibility'])

    # ── 3. 把旧 workspace_id 写入 M2M（仅 workspaces 模式有意义） ─
    op.execute(
        "INSERT INTO knowledge_base_workspaces (id, kb_id, workspace_id, created_at, updated_at) "
        "SELECT gen_random_uuid()::text, id, workspace_id, now(), now() "
        "FROM knowledge_bases "
        "WHERE deleted_at IS NULL AND workspace_id IS NOT NULL AND visibility = 'workspaces'"
    )

    # ── 4. 删除旧字段 ────────────────────────────────────────
    op.drop_index('uq_knowledge_base_name_active', table_name='knowledge_bases')
    op.drop_index('ix_knowledge_bases_workspace_id', table_name='knowledge_bases')
    op.drop_column('knowledge_bases', 'workspace_id')
    op.drop_column('knowledge_bases', 'default_acl_mode')

    # ── 5. 新唯一索引：组织内 (org, name, created_by) 唯一 ────
    op.create_index(
        'uq_knowledge_base_name_active', 'knowledge_bases',
        ['org_id', 'name', 'created_by'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )


def downgrade() -> None:
    # 反向迁移：恢复 workspace_id + default_acl_mode 字段
    op.drop_index('uq_knowledge_base_name_active', table_name='knowledge_bases')
    op.add_column(
        'knowledge_bases',
        sa.Column('default_acl_mode', sa.String(length=16), nullable=False, server_default='workspace'),
    )
    op.add_column(
        'knowledge_bases',
        sa.Column('workspace_id', sa.String(length=36), nullable=True),
    )
    op.execute(
        "UPDATE knowledge_bases SET default_acl_mode = CASE "
        "  WHEN visibility = 'workspaces' THEN 'workspace' "
        "  WHEN visibility = 'global'     THEN 'tenant' "
        "  ELSE 'private' END"
    )
    # 取每个 KB 的首个关联 workspace 回填（信息有损：多 workspace 关联只保留一个）
    op.execute(
        "UPDATE knowledge_bases kb SET workspace_id = ("
        "  SELECT workspace_id FROM knowledge_base_workspaces "
        "  WHERE kb_id = kb.id AND deleted_at IS NULL "
        "  ORDER BY created_at LIMIT 1)"
    )
    op.create_foreign_key(
        'knowledge_bases_workspace_id_fkey',
        'knowledge_bases', 'workspaces',
        ['workspace_id'], ['id'],
    )
    op.create_index('ix_knowledge_bases_workspace_id', 'knowledge_bases', ['workspace_id'])
    op.create_index(
        'uq_knowledge_base_name_active', 'knowledge_bases',
        ['workspace_id', 'name'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )

    op.drop_index('ix_knowledge_bases_visibility', table_name='knowledge_bases')
    op.drop_column('knowledge_bases', 'visibility')

    op.drop_index('uq_kb_workspace_active', table_name='knowledge_base_workspaces')
    op.drop_index('ix_kb_workspace_deleted_at', table_name='knowledge_base_workspaces')
    op.drop_index('ix_kb_workspace_workspace_id', table_name='knowledge_base_workspaces')
    op.drop_index('ix_kb_workspace_kb_id', table_name='knowledge_base_workspaces')
    op.drop_table('knowledge_base_workspaces')
