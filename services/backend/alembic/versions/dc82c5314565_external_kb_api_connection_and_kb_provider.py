"""外部知识库API连接与KB provider字段

Revision ID: dc82c5314565
Revises: 67813b95fe02
Create Date: 2026-07-09 16:06:03.421912

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'dc82c5314565'
down_revision: Union[str, Sequence[str], None] = '67813b95fe02'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'external_knowledge_apis',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('org_id', sa.String(length=36), sa.ForeignKey('organizations.id'), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('endpoint', sa.String(length=512), nullable=False),
        sa.Column('api_key_encrypted', sa.Text(), nullable=False),
        sa.Column('created_by', sa.String(length=36), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_external_knowledge_apis_org_id', 'external_knowledge_apis', ['org_id'])
    op.create_index('ix_external_knowledge_apis_deleted_at', 'external_knowledge_apis', ['deleted_at'])
    op.create_index(
        'uq_external_knowledge_api_name_active', 'external_knowledge_apis',
        ['org_id', 'name'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )

    op.add_column(
        'knowledge_bases',
        sa.Column('provider', sa.String(length=16), nullable=False, server_default='local'),
    )
    op.add_column(
        'knowledge_bases',
        sa.Column(
            'external_api_id', sa.String(length=36),
            sa.ForeignKey('external_knowledge_apis.id'), nullable=True,
        ),
    )
    op.add_column(
        'knowledge_bases',
        sa.Column('external_knowledge_id', sa.String(length=256), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('knowledge_bases', 'external_knowledge_id')
    op.drop_column('knowledge_bases', 'external_api_id')
    op.drop_column('knowledge_bases', 'provider')
    op.drop_index('uq_external_knowledge_api_name_active', table_name='external_knowledge_apis')
    op.drop_index('ix_external_knowledge_apis_deleted_at', table_name='external_knowledge_apis')
    op.drop_index('ix_external_knowledge_apis_org_id', table_name='external_knowledge_apis')
    op.drop_table('external_knowledge_apis')
