"""add_knowledge_base_tables

Revision ID: 7e9a3c2b1d4f
Revises: ca052713434a
Create Date: 2026-05-14 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision: str = '7e9a3c2b1d4f'
down_revision: Union[str, Sequence[str], None] = 'ca052713434a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # pg_trgm 扩展可选，失败不阻塞迁移
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.create_table(
        'knowledge_bases',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('org_id', sa.String(length=36), sa.ForeignKey('organizations.id'), nullable=False),
        sa.Column('workspace_id', sa.String(length=36), sa.ForeignKey('workspaces.id'), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('description', sa.Text(), nullable=False, server_default=''),
        sa.Column('default_acl_mode', sa.String(length=16), nullable=False, server_default='workspace'),
        sa.Column('embedding_model', sa.String(length=64), nullable=True),
        sa.Column('settings', JSONB(), nullable=True),
        sa.Column('created_by', sa.String(length=36), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_knowledge_bases_workspace_id', 'knowledge_bases', ['workspace_id'])
    op.create_index('ix_knowledge_bases_org_id', 'knowledge_bases', ['org_id'])
    op.create_index('ix_knowledge_bases_deleted_at', 'knowledge_bases', ['deleted_at'])
    op.create_index(
        'uq_knowledge_base_name_active', 'knowledge_bases',
        ['workspace_id', 'name'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )

    op.create_table(
        'knowledge_documents',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('kb_id', sa.String(length=36), sa.ForeignKey('knowledge_bases.id'), nullable=False),
        sa.Column('title', sa.String(length=256), nullable=False),
        sa.Column('source_uri', sa.Text(), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('mime_type', sa.String(length=128), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='processing'),
        sa.Column('error_message', sa.Text(), nullable=True),
        sa.Column('created_by', sa.String(length=36), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_knowledge_documents_kb_id', 'knowledge_documents', ['kb_id'])
    op.create_index('ix_knowledge_documents_deleted_at', 'knowledge_documents', ['deleted_at'])
    op.create_index(
        'uq_knowledge_document_hash_active', 'knowledge_documents',
        ['kb_id', 'content_hash'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )

    op.create_table(
        'knowledge_chunks',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column(
            'document_id', sa.String(length=36),
            sa.ForeignKey('knowledge_documents.id', ondelete='CASCADE'),
            nullable=False,
        ),
        sa.Column('ordinal', sa.Integer(), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('char_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_knowledge_chunks_document_ord', 'knowledge_chunks', ['document_id', 'ordinal'])
    op.create_index('ix_knowledge_chunks_deleted_at', 'knowledge_chunks', ['deleted_at'])

    # trgm GIN 索引加速 ILIKE 搜索。要求 pg_trgm 扩展已启用（已在 upgrade 头部 CREATE EXTENSION）。
    op.execute(
        "CREATE INDEX ix_knowledge_chunks_text_trgm ON knowledge_chunks "
        "USING gin (text gin_trgm_ops)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_knowledge_chunks_text_trgm")
    op.drop_index('ix_knowledge_chunks_deleted_at', table_name='knowledge_chunks')
    op.drop_index('ix_knowledge_chunks_document_ord', table_name='knowledge_chunks')
    op.drop_table('knowledge_chunks')

    op.drop_index('uq_knowledge_document_hash_active', table_name='knowledge_documents')
    op.drop_index('ix_knowledge_documents_deleted_at', table_name='knowledge_documents')
    op.drop_index('ix_knowledge_documents_kb_id', table_name='knowledge_documents')
    op.drop_table('knowledge_documents')

    op.drop_index('uq_knowledge_base_name_active', table_name='knowledge_bases')
    op.drop_index('ix_knowledge_bases_deleted_at', table_name='knowledge_bases')
    op.drop_index('ix_knowledge_bases_org_id', table_name='knowledge_bases')
    op.drop_index('ix_knowledge_bases_workspace_id', table_name='knowledge_bases')
    op.drop_table('knowledge_bases')
    # pg_trgm 扩展是共享扩展，downgrade 不移除
