"""llm_usage_logs 增加会话关联与原文指纹

autogenerate 在这个库上还会报出一批与本次无关的历史漂移（node_cards /
performance_snapshots / topology_audit_logs 的删除、clusters 的旧列、
gene→skill 改名遗留的索引名），已全部剔除 —— 那些漂移各有各的来历，
不该搭这趟车。本迁移只动 llm_usage_logs。

Revision ID: cb251443df3c
Revises: 98c03005e9d4
Create Date: 2026-09-10 17:36:44.873234

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'cb251443df3c'
down_revision: Union[str, Sequence[str], None] = '98c03005e9d4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('llm_usage_logs', sa.Column('session_key', sa.String(length=64), nullable=True))
    op.add_column('llm_usage_logs', sa.Column('engine_trace_id', sa.String(length=64), nullable=True))
    op.add_column('llm_usage_logs', sa.Column('request_body_sha256', sa.String(length=64), nullable=True))
    op.add_column('llm_usage_logs', sa.Column('response_body_sha256', sa.String(length=64), nullable=True))
    op.add_column(
        'llm_usage_logs',
        sa.Column('body_truncated', sa.Boolean(), server_default='false', nullable=False),
    )
    op.create_index(
        op.f('ix_llm_usage_logs_session_key'), 'llm_usage_logs', ['session_key'], unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_llm_usage_logs_session_key'), table_name='llm_usage_logs')
    op.drop_column('llm_usage_logs', 'body_truncated')
    op.drop_column('llm_usage_logs', 'response_body_sha256')
    op.drop_column('llm_usage_logs', 'request_body_sha256')
    op.drop_column('llm_usage_logs', 'engine_trace_id')
    op.drop_column('llm_usage_logs', 'session_key')
