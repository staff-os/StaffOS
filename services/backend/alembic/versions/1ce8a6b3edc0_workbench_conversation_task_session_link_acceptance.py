"""工作台对话任务：会话关联与验收标准

给 workspace_tasks 补齐工作台对话内任务跟踪所需的字段：展示序号、会话/run
归属、验收标准、来源。

autogenerate 同时检出了 clusters、performance_snapshots、topology_audit_logs
等表的历史漂移（模型早已移除，迁移未跟上），与本次变更无关，已从本文件剔除，
留给专门的对账迁移处理。

Revision ID: 1ce8a6b3edc0
Revises: 0b0657e15064
Create Date: 2026-08-07 02:38:21.018547

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '1ce8a6b3edc0'
down_revision: Union[str, Sequence[str], None] = '0b0657e15064'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_FK_SESSION = "fk_workspace_tasks_session_id_workbench_sessions"


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('workspace_tasks', sa.Column('seq', sa.Integer(), nullable=True))
    op.add_column('workspace_tasks', sa.Column('session_id', sa.String(length=36), nullable=True))
    op.add_column('workspace_tasks', sa.Column('run_id', sa.String(length=36), nullable=True))
    op.add_column('workspace_tasks', sa.Column('acceptance_criteria', sa.Text(), nullable=True))
    # 存量行必须有值才能满足非空约束，故带 server_default 落库。
    op.add_column('workspace_tasks', sa.Column(
        'origin', sa.String(length=16), nullable=False, server_default='agent',
    ))

    op.create_index(op.f('ix_workspace_tasks_run_id'), 'workspace_tasks', ['run_id'], unique=False)
    op.create_index(op.f('ix_workspace_tasks_seq'), 'workspace_tasks', ['seq'], unique=False)
    op.create_index(op.f('ix_workspace_tasks_session_id'), 'workspace_tasks', ['session_id'], unique=False)
    op.create_foreign_key(
        _FK_SESSION, 'workspace_tasks', 'workbench_sessions',
        ['session_id'], ['id'], ondelete='SET NULL',
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(_FK_SESSION, 'workspace_tasks', type_='foreignkey')
    op.drop_index(op.f('ix_workspace_tasks_session_id'), table_name='workspace_tasks')
    op.drop_index(op.f('ix_workspace_tasks_seq'), table_name='workspace_tasks')
    op.drop_index(op.f('ix_workspace_tasks_run_id'), table_name='workspace_tasks')
    op.drop_column('workspace_tasks', 'origin')
    op.drop_column('workspace_tasks', 'acceptance_criteria')
    op.drop_column('workspace_tasks', 'run_id')
    op.drop_column('workspace_tasks', 'session_id')
    op.drop_column('workspace_tasks', 'seq')
