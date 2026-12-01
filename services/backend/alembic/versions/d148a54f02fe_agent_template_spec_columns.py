"""智能体模板 Spec 与来源模板字段

Revision ID: d148a54f02fe
Revises: f2e3e7bc781d
Create Date: 2026-08-05 09:39:03.123390

autogenerate 同时报出的 performance_snapshots / topology_audit_logs / clusters.* /
ix_knowledge_chunks_text_trgm 等 drop 均为假阳性（CE 下 ee/ models 不加载、裸 SQL 建的
索引不在 metadata 里），已剔除，本迁移只保留本次新增的列。
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'd148a54f02fe'
down_revision: str | Sequence[str] | None = 'f2e3e7bc781d'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('instance_templates', sa.Column('spec', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column('instance_templates', sa.Column('spec_version', sa.Integer(), server_default='1', nullable=False))
    op.add_column('instance_templates', sa.Column('version', sa.String(length=32), server_default='1.0.0', nullable=False))
    op.add_column('instance_templates', sa.Column('category', sa.String(length=32), nullable=True))
    op.add_column('instance_templates', sa.Column('tags', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column('instance_templates', sa.Column('author', sa.String(length=16), server_default='user', nullable=False))
    op.add_column('instance_templates', sa.Column('maturity', sa.String(length=16), server_default='stable', nullable=False))
    op.add_column('instance_templates', sa.Column('sort_order', sa.Integer(), server_default='0', nullable=False))
    op.add_column('instances', sa.Column('template_slug', sa.String(length=128), nullable=True))
    op.add_column('instances', sa.Column('template_version', sa.String(length=32), nullable=True))
    op.add_column('instances', sa.Column('template_apply_result', postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('instances', 'template_apply_result')
    op.drop_column('instances', 'template_version')
    op.drop_column('instances', 'template_slug')
    op.drop_column('instance_templates', 'sort_order')
    op.drop_column('instance_templates', 'maturity')
    op.drop_column('instance_templates', 'author')
    op.drop_column('instance_templates', 'tags')
    op.drop_column('instance_templates', 'category')
    op.drop_column('instance_templates', 'version')
    op.drop_column('instance_templates', 'spec_version')
    op.drop_column('instance_templates', 'spec')
