"""知识库文档入库分块进度字段

Revision ID: d7d4c85899ae
Revises: b9c289d7cb43
Create Date: 2026-05-16 09:06:50.490751

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd7d4c85899ae'
down_revision: Union[str, Sequence[str], None] = 'b9c289d7cb43'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('knowledge_documents', sa.Column(
        'ingest_phase', sa.String(16), nullable=False, server_default='pending',
    ))
    op.add_column('knowledge_documents', sa.Column(
        'processed_chunks', sa.Integer(), nullable=False, server_default='0',
    ))
    op.add_column('knowledge_documents', sa.Column(
        'total_chunks', sa.Integer(), nullable=False, server_default='0',
    ))
    # 已就绪的历史文档：阶段回填为 done，total/processed 由 chunk 行数补齐
    op.execute(
        "UPDATE knowledge_documents SET ingest_phase = 'done' "
        "WHERE status = 'ready'"
    )
    op.execute(
        "UPDATE knowledge_documents SET ingest_phase = 'failed' "
        "WHERE status = 'failed'"
    )
    op.execute(
        "UPDATE knowledge_documents d SET "
        "total_chunks = c.cnt, processed_chunks = c.cnt "
        "FROM (SELECT document_id, COUNT(*) AS cnt "
        "FROM knowledge_chunks GROUP BY document_id) c "
        "WHERE d.id = c.document_id"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('knowledge_documents', 'total_chunks')
    op.drop_column('knowledge_documents', 'processed_chunks')
    op.drop_column('knowledge_documents', 'ingest_phase')
