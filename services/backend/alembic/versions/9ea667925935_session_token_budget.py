"""会话/定时任务的 token 预算

Revision ID: 9ea667925935
Revises: 54785f69b53a
Create Date: 2026-09-01 22:08:19.459971

autogenerate 在 CE edition 下会把 EE 表与历史遗留对象（performance_snapshots、
topology_audit_logs、node_cards、clusters.*、gene->skill 的索引改名、
ix_knowledge_chunks_text_trgm）一律报成 removed，均为假阳性，已剔除。本迁移只动
workbench_sessions 的三列、instance_schedules 的一列，以及 schedule_id 的索引与外键。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '9ea667925935'
down_revision: Union[str, Sequence[str], None] = '54785f69b53a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_FK_SESSION_SCHEDULE = 'fk_workbench_sessions_schedule_id'


def upgrade() -> None:
    """Upgrade schema."""
    # 定时任务的 token 上限，按历次触发**累计**判定。可空 = 无预算。
    op.add_column(
        'instance_schedules',
        sa.Column('budget_tokens', sa.Integer(), nullable=True),
    )

    # 会话是哪个定时任务触发出来的。累计用量靠这个键跨会话求和；
    # ondelete='SET NULL' —— 删了定时任务不该连带删掉历史会话。
    op.add_column(
        'workbench_sessions',
        sa.Column('schedule_id', sa.String(length=36), nullable=True),
    )
    op.create_index(
        op.f('ix_workbench_sessions_schedule_id'),
        'workbench_sessions', ['schedule_id'], unique=False,
    )
    # 显式命名约束：autogenerate 生成的 None 在 downgrade 里 drop 不掉。
    op.create_foreign_key(
        _FK_SESSION_SCHEDULE, 'workbench_sessions', 'instance_schedules',
        ['schedule_id'], ['id'], ondelete='SET NULL',
    )

    # 会话 token 上限；存量会话为空（无预算），读取方按「不限」处理。
    op.add_column(
        'workbench_sessions',
        sa.Column('budget_tokens', sa.Integer(), nullable=True),
    )
    # 预算被移除的时刻。移除是单向的，非空即「此会话永久无预算」。
    op.add_column(
        'workbench_sessions',
        sa.Column('budget_removed_at', sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('workbench_sessions', 'budget_removed_at')
    op.drop_column('workbench_sessions', 'budget_tokens')
    op.drop_constraint(_FK_SESSION_SCHEDULE, 'workbench_sessions', type_='foreignkey')
    op.drop_index(
        op.f('ix_workbench_sessions_schedule_id'), table_name='workbench_sessions',
    )
    op.drop_column('workbench_sessions', 'schedule_id')
    op.drop_column('instance_schedules', 'budget_tokens')
