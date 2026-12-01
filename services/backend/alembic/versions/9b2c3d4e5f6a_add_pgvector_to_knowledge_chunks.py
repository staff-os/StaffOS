"""add_pgvector_to_knowledge_chunks

为 knowledge_chunks 表加 embedding 列（pgvector 不定长 vector）。
维度由各 KnowledgeBase 的 embedding 模型决定，跨 KB 不强制统一，
因此用不带维度的 vector 类型，不建 ivfflat 索引（ivfflat 要求固定维度）。
pgvector 扩展可选：扩展不可用时列以 text 占位，search 自动 fallback 到 ILIKE。

Revision ID: 9b2c3d4e5f6a
Revises: 8a1b2c3d4e5f
Create Date: 2026-05-15 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '9b2c3d4e5f6a'
down_revision: Union[str, Sequence[str], None] = '8a1b2c3d4e5f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 判断 pgvector 是否可用
    #   注意：不能用 try/except 包 CREATE EXTENSION —— 该语句在事务中失败后
    #   整个事务即被 abort，后续语句一律报 InFailedSQLTransactionError。
    #   改用纯 SELECT 预检 pg_available_extensions（不会污染事务）。
    bind = op.get_bind()
    pgvector_available = bind.execute(
        sa.text(
            "SELECT 1 FROM pg_available_extensions WHERE name = 'vector'"
        )
    ).scalar() is not None

    if pgvector_available:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        # 不带维度的 vector：各 KB 可用不同维度的 embedding 模型
        op.execute("ALTER TABLE knowledge_chunks ADD COLUMN embedding vector")
    else:
        # 权限不足或 contrib 未装：列以 text 占位，search 自动降级到 ILIKE
        op.add_column(
            'knowledge_chunks',
            sa.Column('embedding', sa.Text(), nullable=True),
        )


def downgrade() -> None:
    op.execute("ALTER TABLE knowledge_chunks DROP COLUMN IF EXISTS embedding")
    # vector 扩展是共享的，downgrade 不删
