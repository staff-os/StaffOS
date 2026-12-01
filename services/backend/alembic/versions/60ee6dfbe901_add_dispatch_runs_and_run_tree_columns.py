"""add dispatch_runs and run tree columns

统一工作入口（全局调度）的持久化基础：

- 新表 ``dispatch_runs``：一次「目标 → 交付」的编排状态机
- ``workbench_sessions.kind``：区分单聊会话（绑实例）与任务会话（不绑实例）
- ``agent_runs.parent_run_id`` / ``dispatch_run_id``：让一个用户回合展开成 run 树

三处都是新增，存量数据不受影响：``kind`` 带 ``server_default='agent'``，两个
run 树字段可空。

Revision ID: 60ee6dfbe901
Revises: 6b69e7075e69
Create Date: 2026-07-30 15:37:59.995507

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '60ee6dfbe901'
down_revision: Union[str, Sequence[str], None] = '6b69e7075e69'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'dispatch_runs',
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('org_id', sa.String(length=36), nullable=False),
        sa.Column('session_id', sa.String(length=36), nullable=False),
        sa.Column('objective', sa.Text(), nullable=False),
        sa.Column('state', sa.String(length=20), nullable=False),
        sa.Column('triage_decision_id', sa.String(length=36), nullable=True),
        sa.Column('actions', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('error', sa.Text(), nullable=False),
        sa.Column('budget_used', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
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
        sa.ForeignKeyConstraint(['session_id'], ['workbench_sessions.id'], ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
        sa.PrimaryKeyConstraint('id'),
    )
    # 会话详情页按 session_id 拉这条会话的全部编排
    op.create_index(
        'ix_dispatch_run_session', 'dispatch_runs', ['session_id'], unique=False,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    # 恢复未决编排（awaiting_confirm / delegating）按 (user_id, state) 查
    op.create_index(
        'ix_dispatch_run_user_state', 'dispatch_runs', ['user_id', 'state'],
        unique=False, postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.create_index(
        op.f('ix_dispatch_runs_deleted_at'), 'dispatch_runs', ['deleted_at'],
        unique=False,
    )
    op.create_index(
        op.f('ix_dispatch_runs_org_id'), 'dispatch_runs', ['org_id'], unique=False,
    )
    op.create_index(
        op.f('ix_dispatch_runs_user_id'), 'dispatch_runs', ['user_id'], unique=False,
    )

    # 存量会话全部是单聊，server_default 让它们无需回填
    op.add_column(
        'workbench_sessions',
        sa.Column(
            'kind', sa.String(length=16), server_default='agent', nullable=False,
        ),
    )

    op.add_column(
        'agent_runs', sa.Column('parent_run_id', sa.String(length=36), nullable=True),
    )
    op.add_column(
        'agent_runs', sa.Column('dispatch_run_id', sa.String(length=36), nullable=True),
    )
    op.create_index(
        op.f('ix_agent_runs_parent_run_id'), 'agent_runs', ['parent_run_id'],
        unique=False,
    )
    op.create_index(
        op.f('ix_agent_runs_dispatch_run_id'), 'agent_runs', ['dispatch_run_id'],
        unique=False,
    )
    op.create_foreign_key(
        'fk_agent_runs_parent_run_id', 'agent_runs', 'agent_runs',
        ['parent_run_id'], ['id'],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('fk_agent_runs_parent_run_id', 'agent_runs', type_='foreignkey')
    op.drop_index(op.f('ix_agent_runs_dispatch_run_id'), table_name='agent_runs')
    op.drop_index(op.f('ix_agent_runs_parent_run_id'), table_name='agent_runs')
    op.drop_column('agent_runs', 'dispatch_run_id')
    op.drop_column('agent_runs', 'parent_run_id')

    op.drop_column('workbench_sessions', 'kind')

    op.drop_index(op.f('ix_dispatch_runs_user_id'), table_name='dispatch_runs')
    op.drop_index(op.f('ix_dispatch_runs_org_id'), table_name='dispatch_runs')
    op.drop_index(op.f('ix_dispatch_runs_deleted_at'), table_name='dispatch_runs')
    op.drop_index(
        'ix_dispatch_run_user_state', table_name='dispatch_runs',
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.drop_index(
        'ix_dispatch_run_session', table_name='dispatch_runs',
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.drop_table('dispatch_runs')
