"""dispatch run workspace id and temporary workspace flag

Revision ID: a2ef50a77abf
Revises: 1016e5175a0d
Create Date: 2026-08-08 20:19:22.290347

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a2ef50a77abf'
down_revision: Union[str, Sequence[str], None] = '1016e5175a0d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # DispatchRun: 新增 workspace_id 关联临时群聊
    op.add_column('dispatch_runs', sa.Column(
        'workspace_id', sa.String(36),
        sa.ForeignKey('workspaces.id', ondelete='SET NULL'),
        nullable=True,
    ))
    # DispatchRun: 新增 convert_prompted 标记
    op.add_column('dispatch_runs', sa.Column(
        'convert_prompted', sa.Boolean(),
        server_default=sa.text('false'), nullable=False,
    ))
    # Workspace: 新增 is_temporary 标记
    op.add_column('workspaces', sa.Column(
        'is_temporary', sa.Boolean(),
        server_default=sa.text('false'), nullable=False,
    ))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('workspaces', 'is_temporary')
    op.drop_column('dispatch_runs', 'convert_prompted')
    op.drop_column('dispatch_runs', 'workspace_id')
