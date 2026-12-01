"""rename gene tables to skill

Revision ID: 8676ffb2bdee
Revises: 20571d17dc89
Create Date: 2026-08-14 09:58:41.802351

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '8676ffb2bdee'
down_revision: Union[str, Sequence[str], None] = '20571d17dc89'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Rename gene tables/columns/indexes to skill."""
    # 1. Rename tables
    op.rename_table("genes", "skills")
    op.rename_table("instance_genes", "instance_skills")
    op.rename_table("system_required_genes", "system_required_skills")

    # 2. Rename columns in skills table
    op.alter_column("skills", "parent_gene_id", new_column_name="parent_skill_id")

    # 3. Rename columns in instance_skills table
    op.alter_column("instance_skills", "gene_id", new_column_name="skill_id")

    # 4. Rename columns in system_required_skills table
    op.alter_column("system_required_skills", "gene_id", new_column_name="skill_id")

    # 5. Rename columns in instance_templates table
    op.alter_column("instance_templates", "gene_slugs", new_column_name="skill_slugs")

    # 6. Rename columns in workspace_templates table
    op.alter_column("workspace_templates", "gene_assignments", new_column_name="skill_assignments")

    # 7. Drop old indexes and create new ones
    op.drop_index("uq_genes_slug_version_active", table_name="skills")
    op.create_index(
        "uq_skills_slug_version_active",
        "skills",
        ["slug", "version"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.drop_index("uq_instance_gene_active", table_name="instance_skills")
    op.create_index(
        "uq_instance_skill_active",
        "instance_skills",
        ["instance_id", "skill_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.drop_index("uq_system_required_gene_active", table_name="system_required_skills")
    op.create_index(
        "uq_system_required_skill_active",
        "system_required_skills",
        ["skill_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    # 8. Update TemplateItemType enum values: 'gene' -> 'skill' in template_items
    op.execute("UPDATE template_items SET item_type = 'skill' WHERE item_type = 'gene'")


def downgrade() -> None:
    """Revert skill tables/columns/indexes back to gene."""
    # 8. Revert TemplateItemType enum values
    op.execute("UPDATE template_items SET item_type = 'gene' WHERE item_type = 'skill'")

    # 7. Revert indexes
    op.drop_index("uq_system_required_skill_active", table_name="system_required_skills")
    op.create_index(
        "uq_system_required_gene_active",
        "system_required_skills",
        ["skill_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.drop_index("uq_instance_skill_active", table_name="instance_skills")
    op.create_index(
        "uq_instance_gene_active",
        "instance_skills",
        ["instance_id", "skill_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.drop_index("uq_skills_slug_version_active", table_name="skills")
    op.create_index(
        "uq_genes_slug_version_active",
        "skills",
        ["slug", "version"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    # 6. Revert columns in workspace_templates
    op.alter_column("workspace_templates", "skill_assignments", new_column_name="gene_assignments")

    # 5. Revert columns in instance_templates
    op.alter_column("instance_templates", "skill_slugs", new_column_name="gene_slugs")

    # 4. Revert columns in system_required_skills
    op.alter_column("system_required_skills", "skill_id", new_column_name="gene_id")

    # 3. Revert columns in instance_skills
    op.alter_column("instance_skills", "skill_id", new_column_name="gene_id")

    # 2. Revert columns in skills
    op.alter_column("skills", "parent_skill_id", new_column_name="parent_gene_id")

    # 1. Revert table names
    op.rename_table("system_required_skills", "system_required_genes")
    op.rename_table("instance_skills", "instance_genes")
    op.rename_table("skills", "genes")
