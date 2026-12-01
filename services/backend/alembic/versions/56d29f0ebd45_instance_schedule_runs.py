"""instance schedule runs

定时任务的触发历史（``instance_schedule_runs``）+ 自动暂停原因
（``instance_schedules.paused_reason``）。

autogenerate 的输出里还夹着一批与本次无关的假阳性，已剔除：CE 版才有的
``clusters`` 列、pgvector 的 TEXT→VECTOR 类型差异、gene→skill 改名遗留的索引名
（``ix_instance_genes_*`` / ``ix_genes_*`` / ``ix_system_required_genes_*``）、
以及 ``knowledge_chunks`` 的 trgm 索引。它们在别的分支上各有归属，不该被这条迁移
顺手改掉。

Revision ID: 56d29f0ebd45
Revises: 452a6e0568d9
Create Date: 2026-09-02

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '56d29f0ebd45'
down_revision: Union[str, Sequence[str], None] = '452a6e0568d9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'instance_schedule_runs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('schedule_id', sa.String(length=36), nullable=False),
        sa.Column('trigger', sa.String(length=16), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('error_type', sa.String(length=24), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('session_id', sa.String(length=36), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            'created_at', sa.DateTime(timezone=True),
            server_default=sa.text('now()'), nullable=False,
        ),
        sa.Column(
            'updated_at', sa.DateTime(timezone=True),
            server_default=sa.text('now()'), nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ['schedule_id'], ['instance_schedules.id'], ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_instance_schedule_runs_deleted_at'),
        'instance_schedule_runs', ['deleted_at'], unique=False,
    )
    op.create_index(
        'ix_instance_schedule_runs_schedule_created',
        'instance_schedule_runs', ['schedule_id', 'created_at'], unique=False,
    )
    op.create_index(
        op.f('ix_instance_schedule_runs_schedule_id'),
        'instance_schedule_runs', ['schedule_id'], unique=False,
    )

    op.add_column(
        'instance_schedules',
        sa.Column('paused_reason', sa.String(length=200), nullable=True),
    )


def downgrade() -> None:
    op.drop_column('instance_schedules', 'paused_reason')
    op.drop_index(
        op.f('ix_instance_schedule_runs_schedule_id'),
        table_name='instance_schedule_runs',
    )
    op.drop_index(
        'ix_instance_schedule_runs_schedule_created',
        table_name='instance_schedule_runs',
    )
    op.drop_index(
        op.f('ix_instance_schedule_runs_deleted_at'),
        table_name='instance_schedule_runs',
    )
    op.drop_table('instance_schedule_runs')
