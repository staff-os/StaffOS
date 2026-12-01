"""webhook endpoints

出站事件推送的订阅地址（``webhook_endpoints``）。

autogenerate 的输出里还夹着一批与本次无关的假阳性，已剔除：CE 版才有的
``clusters`` 列、pgvector 的 TEXT→VECTOR 类型差异、gene→skill 改名遗留的索引名、
以及 ``knowledge_chunks`` 的 trgm 索引。

Revision ID: 11221267932d
Revises: fabf8faa08ce
Create Date: 2026-09-02

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '11221267932d'
down_revision: Union[str, Sequence[str], None] = 'fabf8faa08ce'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'webhook_endpoints',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('instance_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=64), nullable=False),
        sa.Column('url', sa.String(length=500), nullable=False),
        sa.Column('secret', sa.String(length=64), nullable=False),
        sa.Column(
            'event_types', postgresql.JSONB(astext_type=sa.Text()),
            server_default='[]', nullable=False,
        ),
        sa.Column(
            'is_active', sa.Boolean(), server_default='true', nullable=False,
        ),
        sa.Column(
            'consecutive_failures', sa.Integer(),
            server_default='0', nullable=False,
        ),
        sa.Column('last_delivery_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error', sa.String(length=200), nullable=True),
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
            ['instance_id'], ['instances.id'], ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_webhook_endpoints_deleted_at'),
        'webhook_endpoints', ['deleted_at'], unique=False,
    )
    op.create_index(
        op.f('ix_webhook_endpoints_instance_id'),
        'webhook_endpoints', ['instance_id'], unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f('ix_webhook_endpoints_instance_id'), table_name='webhook_endpoints',
    )
    op.drop_index(
        op.f('ix_webhook_endpoints_deleted_at'), table_name='webhook_endpoints',
    )
    op.drop_table('webhook_endpoints')
