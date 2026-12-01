"""agent_runs 加 stop_reason：区分答完了与等用户

Revision ID: 54785f69b53a
Revises: a13aa25a68bb
Create Date: 2026-09-01 16:24:58.695866

autogenerate 在 CE edition 下会把 EE 表与历史遗留对象（performance_snapshots、
topology_audit_logs、clusters.*、gene->skill 的索引改名、pgvector 列、裸 SQL 建的
ix_knowledge_chunks_text_trgm）一律报成 removed，均为假阳性，已剔除。本迁移只动
agent_runs.stop_reason 这一列。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '54785f69b53a'
down_revision: Union[str, Sequence[str], None] = 'a13aa25a68bb'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 可空：存量 run 没有这个值，读取方按 end_turn 回落；失败/中断的 run 恒为空。
    op.add_column('agent_runs', sa.Column('stop_reason', sa.String(length=24), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('agent_runs', 'stop_reason')
