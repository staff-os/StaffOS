"""移除多租户遗留的库结构：org_ 表改名 system_，去掉 org_id

移除多租户那次重构只改了 ORM 模型，没写迁移，库里仍是 org_llm_keys / org_id 的旧
形状，于是所有走新模型的查询都会 `relation "system_llm_keys" does not exist` 或
`column ... org_id does not exist`。这条迁移把库结构补齐到模型。

口径（**最小可跑**）：
- 5 张 org_* 配置表**改名**为 system_*（不是重建），数据原样保留；
- 各业务表去掉 org_id 列与随之失效的索引，按模型重建不含 org 的索引；
- **不 drop** organizations / org_memberships / admin_memberships / roles /
  invitations / plans / org_oauth_bindings —— 这些表 CE 模型已不加载，留着不影响
  运行，数据也还能回查，真要清另开一次；
- 不动 ldap_configs / performance_snapshots / topology_audit_logs（EE 侧模型 CE 不
  加载，autogenerate 会误报要 drop）与 clusters 的历史列（provider / auth_type 等，
  都有默认值，不挡写入）。

改名前先按新的唯一键去重：旧库每个组织各有一份配置，合成全局单份后会撞唯一索引。
去重按软删除做（保留 created_at 最早的一条），不物理删数据。

Revision ID: 6762caca8007
Revises: 41c19232ff31
Create Date: 2026-08-07 21:07:10.436058

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '6762caca8007'
down_revision: Union[str, Sequence[str], None] = '41c19232ff31'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# 业务表上要去掉的 org_id：(表名, 该表上要先删掉的索引/约束)
_ORG_ID_TABLES = [
    "agent_capability_profiles",
    "clusters",
    "dispatch_runs",
    "external_knowledge_apis",
    "genes",
    "instance_backups",
    "instance_templates",
    "instances",
    "knowledge_bases",
    "llm_usage_logs",
    "operation_audit_logs",
    "projects",
    "task_cases",
    "triage_decisions",
    "user_llm_configs",
    "workspace_deploys",
    "workspace_templates",
    "workspaces",
]

# 旧的、随 org_id 一起失效的索引。用 IF EXISTS 是因为不同年代的库里这些名字并不齐全。
_DROP_INDEXES = [
    "ix_agent_capability_profile_org_stale",
    "ix_agent_capability_profiles_org_id",
    "ix_clusters_org_id",
    "uq_clusters_name_org",
    "ix_dispatch_runs_org_id",
    "ix_external_knowledge_apis_org_id",
    "uq_external_knowledge_api_name_active",
    "uq_genes_slug_version_org_active",
    "ix_instance_backups_org_id",
    "uq_instance_templates_slug_org_active",
    "ix_instances_org_id",
    "uq_instances_slug_org_active",
    "ix_knowledge_bases_org_id",
    "uq_knowledge_base_name_active",
    "ix_llm_usage_logs_org_llm_key_id",
    "ix_operation_audit_logs_org_id",
    "ix_project_org_status",
    "ix_projects_org_id",
    "uq_project_default_per_org",
    "ix_task_case_org_status",
    "ix_task_cases_org_id",
    "ix_triage_decisions_org_id",
    "ix_user_llm_configs_org_id",
    "uq_user_llm_configs_user_org_provider",
    "ix_workspace_deploys_org_id",
    "uq_workspace_templates_org_name",
    "ix_workspaces_org_id",
    "uq_workspace_workbench_per_user",
    # 5 张配置表上的旧索引
    "ix_org_llm_keys_deleted_at",
    "ix_org_llm_keys_org_id",
    "uq_org_llm_keys_default",
    "uq_org_llm_keys_org_provider",
    "ix_org_embedding_models_deleted_at",
    "ix_org_embedding_models_org_id",
    "uq_org_embedding_models_org_name",
    "ix_org_rerank_models_deleted_at",
    "ix_org_rerank_models_org_id",
    "uq_org_rerank_models_org_name",
    "ix_org_required_genes_deleted_at",
    "ix_org_required_genes_org_id",
    "uq_org_required_gene_active",
    "ix_org_smtp_configs_deleted_at",
    "ix_org_smtp_configs_org_id",
    "uq_org_smtp_config_active",
]

# 指向 organizations（或旧 org_llm_keys）的外键。约束名各库不一，统统 IF EXISTS。
_DROP_CONSTRAINTS = [
    ("agent_capability_profiles", "agent_capability_profiles_org_id_fkey"),
    ("clusters", "fk_clusters_org_id"),
    ("clusters", "clusters_org_id_fkey"),
    ("dispatch_runs", "dispatch_runs_org_id_fkey"),
    ("external_knowledge_apis", "external_knowledge_apis_org_id_fkey"),
    ("genes", "genes_org_id_fkey"),
    ("instance_backups", "instance_backups_org_id_fkey"),
    ("instance_templates", "instance_templates_org_id_fkey"),
    ("instances", "instances_org_id_fkey"),
    ("knowledge_bases", "knowledge_bases_org_id_fkey"),
    ("llm_usage_logs", "llm_usage_logs_org_llm_key_id_fkey"),
    ("projects", "projects_org_id_fkey"),
    ("task_cases", "task_cases_org_id_fkey"),
    ("triage_decisions", "triage_decisions_org_id_fkey"),
    ("user_llm_configs", "user_llm_configs_org_id_fkey"),
    ("user_llm_configs", "user_llm_configs_org_llm_key_id_fkey"),
    ("users", "fk_users_current_org_id"),
    ("users", "users_current_org_id_fkey"),
    ("workspace_deploys", "workspace_deploys_org_id_fkey"),
    ("workspace_templates", "workspace_templates_org_id_fkey"),
    ("workspaces", "workspaces_org_id_fkey"),
]

_RENAMES = [
    ("org_llm_keys", "system_llm_keys"),
    ("org_embedding_models", "system_embedding_models"),
    ("org_rerank_models", "system_rerank_models"),
    ("org_required_genes", "system_required_genes"),
    ("org_smtp_configs", "system_smtp_configs"),
]


def _dedupe(table: str, key: str | None) -> str:
    """按新唯一键留一条、其余软删除。``key`` 为 None 表示全表只留一条。"""
    if key is None:
        return f"""
            UPDATE {table} SET deleted_at = now()
            WHERE deleted_at IS NULL AND id <> (
                SELECT id FROM {table} WHERE deleted_at IS NULL
                ORDER BY created_at, id LIMIT 1
            )
        """
    return f"""
        UPDATE {table} SET deleted_at = now()
        WHERE deleted_at IS NULL AND id NOT IN (
            SELECT DISTINCT ON ({key}) id FROM {table}
            WHERE deleted_at IS NULL ORDER BY {key}, created_at, id
        )
    """


def upgrade() -> None:
    """Upgrade schema."""
    conn = op.get_bind()

    # ── 1. 配置表按新唯一键去重（旧库每组织一份，合并成全局一份）────────────
    conn.execute(sa.text(_dedupe("org_llm_keys", "provider")))
    conn.execute(sa.text(_dedupe("org_embedding_models", "name")))
    conn.execute(sa.text(_dedupe("org_rerank_models", "name")))
    conn.execute(sa.text(_dedupe("org_required_genes", "gene_id")))
    conn.execute(sa.text(_dedupe("org_smtp_configs", None)))
    # 默认模型原本每组织一条，合并后只能留一条
    conn.execute(sa.text("""
        UPDATE org_llm_keys SET is_default = false, default_model = NULL
        WHERE deleted_at IS NULL AND is_default AND id <> (
            SELECT id FROM org_llm_keys
            WHERE deleted_at IS NULL AND is_default
            ORDER BY created_at, id LIMIT 1
        )
    """))

    # ── 2. 先拆掉旧索引与外键，列才删得掉 ──────────────────────────────────
    for name in _DROP_INDEXES:
        op.execute(f'DROP INDEX IF EXISTS "{name}"')
    for table, name in _DROP_CONSTRAINTS:
        op.execute(f'ALTER TABLE "{table}" DROP CONSTRAINT IF EXISTS "{name}"')

    # ── 3. 配置表改名 + 去掉 org 相关列 ────────────────────────────────────
    for old, new in _RENAMES:
        op.rename_table(old, new)
        op.drop_column(new, "org_id")
    # org_token_limit 是「按组织限额」，模型里只剩 system_token_limit
    op.drop_column("system_llm_keys", "org_token_limit")

    # 引用旧表的外键列改名（改名而非新增+删除，历史用量记录不丢）
    op.alter_column(
        "llm_usage_logs", "org_llm_key_id", new_column_name="system_llm_key_id",
    )
    op.alter_column(
        "user_llm_configs", "org_llm_key_id", new_column_name="system_llm_key_id",
    )

    # ── 4. 业务表去掉 org_id ───────────────────────────────────────────────
    for table in _ORG_ID_TABLES:
        op.drop_column(table, "org_id")
    op.drop_column("users", "current_org_id")

    # ── 5. 按模型重建索引（不含 org）───────────────────────────────────────
    op.create_index(
        "ix_system_llm_keys_deleted_at", "system_llm_keys", ["deleted_at"],
    )
    op.create_index(
        "uq_system_llm_keys_provider", "system_llm_keys", ["provider"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_system_llm_keys_default", "system_llm_keys", ["is_default"],
        unique=True,
        postgresql_where=sa.text("is_default = true AND deleted_at IS NULL"),
    )
    op.create_index(
        "ix_system_embedding_models_deleted_at", "system_embedding_models",
        ["deleted_at"],
    )
    op.create_index(
        "uq_system_embedding_models_name", "system_embedding_models", ["name"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_system_rerank_models_deleted_at", "system_rerank_models", ["deleted_at"],
    )
    op.create_index(
        "uq_system_rerank_models_name", "system_rerank_models", ["name"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_system_required_genes_deleted_at", "system_required_genes",
        ["deleted_at"],
    )
    op.create_index(
        "uq_system_required_gene_active", "system_required_genes", ["gene_id"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_system_smtp_configs_deleted_at", "system_smtp_configs", ["deleted_at"],
    )
    # 全局单条：唯一键取常量表达式，每一活行算出同一个键值
    op.execute(
        "CREATE UNIQUE INDEX uq_system_smtp_config_active "
        "ON system_smtp_configs ((true)) WHERE deleted_at IS NULL"
    )

    op.create_index(
        "ix_llm_usage_logs_system_llm_key_id", "llm_usage_logs",
        ["system_llm_key_id"],
    )
    op.create_foreign_key(
        "llm_usage_logs_system_llm_key_id_fkey", "llm_usage_logs",
        "system_llm_keys", ["system_llm_key_id"], ["id"],
    )
    op.create_foreign_key(
        "user_llm_configs_system_llm_key_id_fkey", "user_llm_configs",
        "system_llm_keys", ["system_llm_key_id"], ["id"],
    )

    op.create_index(
        "ix_agent_capability_profile_stale", "agent_capability_profiles", ["stale"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_clusters_name_active", "clusters", ["name"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_external_knowledge_api_name_active", "external_knowledge_apis", ["name"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_genes_slug_version_active", "genes", ["slug", "version"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_instance_templates_slug_active", "instance_templates", ["slug"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_instances_slug_active", "instances", ["slug"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_knowledge_base_name_active", "knowledge_bases", ["name", "created_by"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_project_status", "projects", ["status"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_task_case_status", "task_cases", ["status"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_user_llm_configs_user_provider", "user_llm_configs",
        ["user_id", "provider"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_workspace_templates_name", "workspace_templates", ["name"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_workspace_workbench_per_user", "workspaces", ["created_by"],
        unique=True,
        postgresql_where=sa.text("is_workbench = true AND deleted_at IS NULL"),
    )


def downgrade() -> None:
    """Downgrade schema.

    结构可以回到旧形状，**org_id 里的值回不来** —— 列被删时值就没了，回滚后一律为
    NULL，并且旧库上那些 NOT NULL 也只能放宽成可空。回滚只用于「升级后立刻发现不对
    要退回去」，不是数据恢复手段。
    """
    for name in (
        "uq_workspace_workbench_per_user", "uq_workspace_templates_name",
        "uq_user_llm_configs_user_provider", "ix_task_case_status",
        "ix_project_status", "uq_knowledge_base_name_active",
        "uq_instances_slug_active", "uq_instance_templates_slug_active",
        "uq_genes_slug_version_active", "uq_external_knowledge_api_name_active",
        "uq_clusters_name_active", "ix_agent_capability_profile_stale",
        "ix_llm_usage_logs_system_llm_key_id", "uq_system_smtp_config_active",
        "ix_system_smtp_configs_deleted_at", "uq_system_required_gene_active",
        "ix_system_required_genes_deleted_at", "uq_system_rerank_models_name",
        "ix_system_rerank_models_deleted_at", "uq_system_embedding_models_name",
        "ix_system_embedding_models_deleted_at", "uq_system_llm_keys_default",
        "uq_system_llm_keys_provider", "ix_system_llm_keys_deleted_at",
    ):
        op.execute(f'DROP INDEX IF EXISTS "{name}"')
    for table, name in (
        ("llm_usage_logs", "llm_usage_logs_system_llm_key_id_fkey"),
        ("user_llm_configs", "user_llm_configs_system_llm_key_id_fkey"),
    ):
        op.execute(f'ALTER TABLE "{table}" DROP CONSTRAINT IF EXISTS "{name}"')

    op.add_column("users", sa.Column("current_org_id", sa.String(36), nullable=True))
    for table in _ORG_ID_TABLES:
        op.add_column(table, sa.Column("org_id", sa.String(36), nullable=True))

    op.alter_column(
        "user_llm_configs", "system_llm_key_id", new_column_name="org_llm_key_id",
    )
    op.alter_column(
        "llm_usage_logs", "system_llm_key_id", new_column_name="org_llm_key_id",
    )

    op.add_column(
        "system_llm_keys", sa.Column("org_token_limit", sa.BigInteger(), nullable=True),
    )
    for old, new in _RENAMES:
        op.add_column(new, sa.Column("org_id", sa.String(36), nullable=True))
        op.rename_table(new, old)

    op.create_index("ix_org_llm_keys_deleted_at", "org_llm_keys", ["deleted_at"])
    op.create_index("ix_org_llm_keys_org_id", "org_llm_keys", ["org_id"])
    op.create_index(
        "uq_org_llm_keys_org_provider", "org_llm_keys", ["org_id", "provider"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_org_llm_keys_default", "org_llm_keys", ["org_id"],
        unique=True,
        postgresql_where=sa.text("is_default = true AND deleted_at IS NULL"),
    )
    op.create_index(
        "ix_org_embedding_models_deleted_at", "org_embedding_models", ["deleted_at"],
    )
    op.create_index("ix_org_embedding_models_org_id", "org_embedding_models", ["org_id"])
    op.create_index(
        "uq_org_embedding_models_org_name", "org_embedding_models", ["org_id", "name"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_org_rerank_models_deleted_at", "org_rerank_models", ["deleted_at"],
    )
    op.create_index("ix_org_rerank_models_org_id", "org_rerank_models", ["org_id"])
    op.create_index(
        "uq_org_rerank_models_org_name", "org_rerank_models", ["org_id", "name"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_org_required_genes_deleted_at", "org_required_genes", ["deleted_at"],
    )
    op.create_index("ix_org_required_genes_org_id", "org_required_genes", ["org_id"])
    op.create_index(
        "uq_org_required_gene_active", "org_required_genes", ["org_id", "gene_id"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_org_smtp_configs_deleted_at", "org_smtp_configs", ["deleted_at"],
    )
    op.create_index(
        "uq_org_smtp_config_active", "org_smtp_configs", ["org_id"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_index("ix_llm_usage_logs_org_llm_key_id", "llm_usage_logs", ["org_llm_key_id"])
    op.create_index("ix_instances_org_id", "instances", ["org_id"])
    op.create_index(
        "uq_instances_slug_org_active", "instances", ["org_id", "slug"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index("ix_clusters_org_id", "clusters", ["org_id"])
    op.create_index(
        "uq_clusters_name_org", "clusters", ["org_id", "name"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index("ix_agent_capability_profiles_org_id", "agent_capability_profiles", ["org_id"])
    op.create_index("ix_dispatch_runs_org_id", "dispatch_runs", ["org_id"])
    op.create_index("ix_external_knowledge_apis_org_id", "external_knowledge_apis", ["org_id"])
    op.create_index("ix_instance_backups_org_id", "instance_backups", ["org_id"])
    op.create_index("ix_knowledge_bases_org_id", "knowledge_bases", ["org_id"])
    op.create_index("ix_operation_audit_logs_org_id", "operation_audit_logs", ["org_id"])
    op.create_index("ix_projects_org_id", "projects", ["org_id"])
    op.create_index("ix_task_cases_org_id", "task_cases", ["org_id"])
    op.create_index("ix_triage_decisions_org_id", "triage_decisions", ["org_id"])
    op.create_index("ix_user_llm_configs_org_id", "user_llm_configs", ["org_id"])
    op.create_index("ix_workspace_deploys_org_id", "workspace_deploys", ["org_id"])
    op.create_index("ix_workspaces_org_id", "workspaces", ["org_id"])
    op.create_index(
        "uq_user_llm_configs_user_org_provider", "user_llm_configs",
        ["user_id", "org_id", "provider"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_workspace_templates_org_name", "workspace_templates", ["org_id", "name"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_workspace_workbench_per_user", "workspaces", ["org_id", "created_by"],
        unique=True,
        postgresql_where=sa.text("is_workbench = true AND deleted_at IS NULL"),
    )
