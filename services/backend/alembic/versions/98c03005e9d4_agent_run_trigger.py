"""agent run trigger

给 AgentRun 加一列「这一轮是谁发起的」。此前「一次用户消息一个 run」是隐含前提，
定时任务、编排、以及引擎自己开的那种轮次在库里与用户提问长得一模一样，审计时分不
出来；前端也需要它给「后台任务完成后的自动汇报」打标识。

存量行统一回填 user —— 那是加这一列之前唯一的语义。

autogenerate 另外报了一批 topology_audit_logs / performance_snapshots / node_cards /
clusters.* / instance_skills 索引改名之类的 diff，全是 CE 版不加载 ee/ models 造成的
假阳性（见 docs 与 AGENTS.md 的说明），已剔除，本迁移只动 agent_runs。

Revision ID: 98c03005e9d4
Revises: d5a71c3e8b94
Create Date: 2026-09-09 21:05:11.863382

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '98c03005e9d4'
down_revision: Union[str, Sequence[str], None] = 'd5a71c3e8b94'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 先可空建列再回填最后收紧：直接 NOT NULL 会在有数据的库上失败，而挂
    # server_default 会让此后每次 autogenerate 都报一条与模型不符的 diff。
    op.add_column(
        'agent_runs', sa.Column('trigger', sa.String(length=24), nullable=True),
    )
    op.execute("UPDATE agent_runs SET trigger = 'user' WHERE trigger IS NULL")
    op.alter_column('agent_runs', 'trigger', nullable=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('agent_runs', 'trigger')
