"""workbench session effort override

Revision ID: ac3adf2f8349
Revises: 11221267932d
Create Date: 2026-09-05 12:58:59.448023

自动生成的版本里还带进来一大批与本次无关的东西——删三张表（topology_audit_logs、
node_cards、performance_snapshots）、删 clusters 的七个列、以及一批索引改名。
那些是仓库里既有的 model 与 DB 漂移，不是这次改出来的，跟着落地会直接删掉线上
数据。这里只保留本次真正要加的那一列。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'ac3adf2f8349'
down_revision: Union[str, Sequence[str], None] = '11221267932d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'workbench_sessions',
        sa.Column('effort_override', sa.String(length=16), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('workbench_sessions', 'effort_override')
