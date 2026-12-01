"""智能体配置版本 + 会话钉版本

Revision ID: 452a6e0568d9
Revises: 9ea667925935
Create Date: 2026-09-02 09:41:12.338204

autogenerate 在 CE edition 下会把 EE 表与历史遗留对象（performance_snapshots、
topology_audit_logs、node_cards、clusters.*、gene->skill 的索引改名、
ix_knowledge_chunks_text_trgm）一律报成 removed，均为假阳性，已剔除。本迁移只新建
agent_config_versions 表，并给 workbench_sessions 加 agent_config_version 一列。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '452a6e0568d9'
down_revision: Union[str, Sequence[str], None] = '9ea667925935'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # AI 员工「有效配置」的不可变快照。与 deploy_records（算力那条线）互不相干。
    op.create_table(
        'agent_config_versions',
        sa.Column('instance_id', sa.String(length=36), nullable=False),
        # 每实例自增，从 1 开始 —— 用户看到的是「这个员工的 v3」
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('snapshot', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        # 规范化快照的 sha256，no-op 检测用：配置没实质变化就复用现有版本
        sa.Column('snapshot_hash', sa.String(length=64), nullable=False),
        # 归档而非删除：已钉住该版本的会话仍要查得到，否则归因链断在这里
        sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            'created_at', sa.DateTime(timezone=True),
            server_default=sa.text('now()'), nullable=False,
        ),
        sa.Column(
            'updated_at', sa.DateTime(timezone=True),
            server_default=sa.text('now()'), nullable=False,
        ),
        sa.ForeignKeyConstraint(['instance_id'], ['instances.id'], ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'ix_agent_config_version_instance_latest', 'agent_config_versions',
        ['instance_id', 'version'], unique=False,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.create_index(
        op.f('ix_agent_config_versions_deleted_at'), 'agent_config_versions',
        ['deleted_at'], unique=False,
    )
    op.create_index(
        op.f('ix_agent_config_versions_instance_id'), 'agent_config_versions',
        ['instance_id'], unique=False,
    )
    op.create_index(
        'uq_agent_config_version_instance_version', 'agent_config_versions',
        ['instance_id', 'version'], unique=True,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )

    # 建会话那一刻的配置版本。存量会话为空 —— 它们没有归因记录，读取方按
    # 「不知道」处理（不提示配置漂移），不要回填成 1 假装有。
    op.add_column(
        'workbench_sessions',
        sa.Column('agent_config_version', sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('workbench_sessions', 'agent_config_version')
    op.drop_index(
        'uq_agent_config_version_instance_version', table_name='agent_config_versions',
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.drop_index(
        op.f('ix_agent_config_versions_instance_id'), table_name='agent_config_versions',
    )
    op.drop_index(
        op.f('ix_agent_config_versions_deleted_at'), table_name='agent_config_versions',
    )
    op.drop_index(
        'ix_agent_config_version_instance_latest', table_name='agent_config_versions',
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.drop_table('agent_config_versions')
