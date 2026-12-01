"""knowledge_chunks embedding 列放开为不定长 vector

历史问题：迁移 9b2c3d4e5f6a 最初把 embedding 建成 vector(1536) + ivfflat 索引，
后被原地改写为不定长 vector，但未新建 ALTER 迁移。已跑过旧版本的库至今仍是
vector(1536)，插入非 1536 维向量（如本地模型 512 维）会报
"expected 1536 dimensions"。本迁移把残留的定长列放开为不定长 vector。

Revision ID: 150b4769a699
Revises: d7d4c85899ae
Create Date: 2026-05-16 11:12:06.976005

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '150b4769a699'
down_revision: Union[str, Sequence[str], None] = 'd7d4c85899ae'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    bind = op.get_bind()
    # 查 embedding 列的实际类型：typname='vector' 且 atttypmod != -1 表示带维度约束。
    # pgvector 不可用时列为 text 占位，typname='text'，无需处理。
    row = bind.execute(sa.text(
        "SELECT t.typname, a.atttypmod "
        "FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid "
        "JOIN pg_type t ON t.oid = a.atttypid "
        "WHERE c.relname = 'knowledge_chunks' AND a.attname = 'embedding' "
        "AND a.attnum > 0 AND NOT a.attisdropped"
    )).first()
    if row is None:
        return
    typname, typmod = row
    if typname != 'vector' or typmod == -1:
        # 非 vector 列（text 占位）或已是不定长，无需处理
        return
    # 定长 vector(N)：先删旧 ivfflat 索引（要求固定维度），再放开维度约束
    op.execute("DROP INDEX IF EXISTS ix_knowledge_chunks_embedding")
    op.execute("ALTER TABLE knowledge_chunks ALTER COLUMN embedding TYPE vector")


def downgrade() -> None:
    """Downgrade schema.

    不可逆：放开维度约束后各行维度可能已不一致，无法安全重新收紧。
    """
    pass
