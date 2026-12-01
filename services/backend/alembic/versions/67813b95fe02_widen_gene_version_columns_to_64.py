"""widen gene version columns to 64

Revision ID: 67813b95fe02
Revises: dcf5be4c403f
Create Date: 2026-06-27 13:40:17.736696

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '67813b95fe02'
down_revision: Union[str, Sequence[str], None] = 'dcf5be4c403f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 部分 registry（如 SkillHub）使用日历版本号（例如 20260626.152234.1，17 位），
    # 超过原 varchar(16) 上限会导致安装时写库失败，统一放宽到 64。
    op.alter_column(
        'genes', 'version',
        existing_type=sa.String(length=16),
        type_=sa.String(length=64),
        existing_nullable=False,
    )
    op.alter_column(
        'instance_genes', 'installed_version',
        existing_type=sa.String(length=16),
        type_=sa.String(length=64),
        existing_nullable=True,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.alter_column(
        'instance_genes', 'installed_version',
        existing_type=sa.String(length=64),
        type_=sa.String(length=16),
        existing_nullable=True,
    )
    op.alter_column(
        'genes', 'version',
        existing_type=sa.String(length=64),
        type_=sa.String(length=16),
        existing_nullable=False,
    )
