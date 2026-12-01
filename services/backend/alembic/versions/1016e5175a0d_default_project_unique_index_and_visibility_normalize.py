"""补默认项目唯一索引与共享可见性取值归一

上一步 6762caca8007 drop 掉了按 org_id 分组的 uq_project_default_per_org，却没建
单租户下的替代品 —— 默认项目于是失去了「全站只有一个」的约束。这里用常量表达式
索引补上：谓词内每一行都算出同一个键值，最多只能存在一行。

另一件是 instances.agent_visibility 的取值。读路径（apply_accessible_filter、
project_scope.instance_scope_clause）判的是 'global'，写路径（PATCH
/instances/{id}/visibility 与前端共享开关）写的却是 'org'，共享开关实际一直是
失效的 —— 打开后没有任何列表会把它算作共享。统一到 'global'，存量数据一并改写。

Revision ID: 1016e5175a0d
Revises: 6762caca8007
Create Date: 2026-08-08 08:42:28.433531

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '1016e5175a0d'
down_revision: Union[str, Sequence[str], None] = '6762caca8007'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 全站唯一的默认项目。谓词已把范围收敛到 is_default = true，键取该列即可 ——
    # 与 uq_system_llm_keys_default 同一写法。建索引前先把多余的默认项目降级，
    # 旧库每组织一条，合并成全站单条会撞唯一索引。
    op.execute(
        """
        UPDATE projects SET is_default = false
        WHERE deleted_at IS NULL AND is_default AND id <> (
            SELECT id FROM projects
            WHERE deleted_at IS NULL AND is_default
            ORDER BY created_at ASC LIMIT 1
        )
        """
    )
    op.create_index(
        "uq_project_default", "projects", ["is_default"], unique=True,
        postgresql_where=sa.text("is_default = true AND deleted_at IS NULL"),
    )
    op.execute(
        "UPDATE instances SET agent_visibility = 'global' "
        "WHERE agent_visibility = 'org'"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("UPDATE instances SET agent_visibility = 'org' WHERE agent_visibility = 'global'")
    op.drop_index(
        "uq_project_default", table_name="projects",
        postgresql_where=sa.text("is_default = true AND deleted_at IS NULL"),
    )
