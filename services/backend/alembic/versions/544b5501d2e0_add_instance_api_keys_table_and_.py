"""add instance_api_keys table and external session kind

Revision ID: 544b5501d2e0
Revises: a3d7e51c9f24
Create Date: 2026-08-12 16:25:38.656781

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '544b5501d2e0'
down_revision: Union[str, Sequence[str], None] = 'a3d7e51c9f24'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('instance_api_keys',
        sa.Column('instance_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=64), nullable=False),
        sa.Column('key_prefix', sa.String(length=16), nullable=False),
        sa.Column('key_hash', sa.String(length=64), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('is_active', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], ),
        sa.ForeignKeyConstraint(['instance_id'], ['instances.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_instance_api_keys_deleted_at'),
        'instance_api_keys', ['deleted_at'], unique=False,
    )
    op.create_index(
        op.f('ix_instance_api_keys_instance_id'),
        'instance_api_keys', ['instance_id'], unique=False,
    )
    op.create_index(
        'uq_instance_api_keys_key_hash_active',
        'instance_api_keys', ['key_hash'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        'uq_instance_api_keys_key_hash_active',
        table_name='instance_api_keys',
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.drop_index(
        op.f('ix_instance_api_keys_instance_id'),
        table_name='instance_api_keys',
    )
    op.drop_index(
        op.f('ix_instance_api_keys_deleted_at'),
        table_name='instance_api_keys',
    )
    op.drop_table('instance_api_keys')
