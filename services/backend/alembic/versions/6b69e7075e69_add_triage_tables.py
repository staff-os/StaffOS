"""add triage tables

新增智能体分诊两张表：

- ``agent_capability_profiles`` 能力画像（一个实例一行，随其配置变化重算）
- ``triage_decisions`` 分诊决策留痕

``embedding`` 列沿用 ``9b2c3d4e5f6a`` 的 pgvector 软依赖范式：扩展可用时建
不带维度的 ``vector`` 列（画像用内置本地模型，维度固定，但不建 ivfflat 索引
以免与知识库的多模型场景冲突），不可用时以 ``text`` 占位，匹配自动降级为关键词。

Revision ID: 6b69e7075e69
Revises: 26ee390e995b
Create Date: 2026-07-30 12:39:48.639575

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '6b69e7075e69'
down_revision: Union[str, Sequence[str], None] = '26ee390e995b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_embedding_column() -> None:
    """按 pgvector 可用性决定 embedding 列类型。

    不能用 try/except 包 CREATE EXTENSION —— 该语句在事务中失败后整个事务即被
    abort。改用纯 SELECT 预检 pg_available_extensions（不污染事务）。
    """
    bind = op.get_bind()
    pgvector_available = bind.execute(
        sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
    ).scalar() is not None

    if pgvector_available:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        op.execute("ALTER TABLE agent_capability_profiles ADD COLUMN embedding vector")
    else:
        op.add_column(
            'agent_capability_profiles',
            sa.Column('embedding', sa.Text(), nullable=True),
        )


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'agent_capability_profiles',
        sa.Column('instance_id', sa.String(length=36), nullable=False),
        sa.Column('org_id', sa.String(length=36), nullable=True),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('keywords', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('source_hash', sa.String(length=64), nullable=False),
        sa.Column('stale', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('refreshed_at', sa.DateTime(timezone=True), nullable=True),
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
        sa.ForeignKeyConstraint(['instance_id'], ['instances.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id'], ),
        sa.PrimaryKeyConstraint('id'),
    )
    _add_embedding_column()
    op.create_index(
        'ix_agent_capability_profile_org_stale', 'agent_capability_profiles',
        ['org_id', 'stale'], unique=False,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.create_index(
        op.f('ix_agent_capability_profiles_deleted_at'),
        'agent_capability_profiles', ['deleted_at'], unique=False,
    )
    op.create_index(
        op.f('ix_agent_capability_profiles_instance_id'),
        'agent_capability_profiles', ['instance_id'], unique=False,
    )
    op.create_index(
        op.f('ix_agent_capability_profiles_org_id'),
        'agent_capability_profiles', ['org_id'], unique=False,
    )
    # 软删除下的唯一约束用 Partial Unique Index
    op.create_index(
        'uq_agent_capability_profile_instance', 'agent_capability_profiles',
        ['instance_id'], unique=True,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )

    op.create_table(
        'triage_decisions',
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('objective', sa.Text(), nullable=False),
        sa.Column('objective_hash', sa.String(length=64), nullable=False),
        sa.Column('decision', sa.String(length=16), nullable=False),
        sa.Column(
            'candidate_ids', postgresql.JSONB(astext_type=sa.Text()), nullable=True,
        ),
        sa.Column('chosen_ids', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('coordinator_id', sa.String(length=36), nullable=True),
        sa.Column('confidence', sa.Float(), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('llm_used', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('result_session_id', sa.String(length=36), nullable=True),
        sa.Column('result_workspace_id', sa.String(length=36), nullable=True),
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
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id'], ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
        sa.PrimaryKeyConstraint('id'),
    )
    # 幂等复用按 (user_id, objective_hash) 查，走这条复合索引
    op.create_index(
        'ix_triage_decision_user_hash', 'triage_decisions',
        ['user_id', 'objective_hash'], unique=False,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.create_index(
        op.f('ix_triage_decisions_deleted_at'), 'triage_decisions',
        ['deleted_at'], unique=False,
    )
    op.create_index(
        op.f('ix_triage_decisions_org_id'), 'triage_decisions',
        ['org_id'], unique=False,
    )
    op.create_index(
        op.f('ix_triage_decisions_user_id'), 'triage_decisions',
        ['user_id'], unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_triage_decisions_user_id'), table_name='triage_decisions')
    op.drop_index(op.f('ix_triage_decisions_org_id'), table_name='triage_decisions')
    op.drop_index(op.f('ix_triage_decisions_deleted_at'), table_name='triage_decisions')
    op.drop_index(
        'ix_triage_decision_user_hash', table_name='triage_decisions',
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.drop_table('triage_decisions')
    op.drop_index(
        'uq_agent_capability_profile_instance',
        table_name='agent_capability_profiles',
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.drop_index(
        op.f('ix_agent_capability_profiles_org_id'),
        table_name='agent_capability_profiles',
    )
    op.drop_index(
        op.f('ix_agent_capability_profiles_instance_id'),
        table_name='agent_capability_profiles',
    )
    op.drop_index(
        op.f('ix_agent_capability_profiles_deleted_at'),
        table_name='agent_capability_profiles',
    )
    op.drop_index(
        'ix_agent_capability_profile_org_stale',
        table_name='agent_capability_profiles',
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.drop_table('agent_capability_profiles')
    # vector 扩展是共享的，downgrade 不删
