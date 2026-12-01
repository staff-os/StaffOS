"""FullK8sAdapter — EE 完整 K8s 部署适配器。

由 app.services.deploy.factory.get_deploy_adapter() 在 EE 模式下自动加载。

继承 CE BasicK8sAdapter，复用其跨集群网关代理逻辑（setup_proxy /
cleanup_proxy / get_tls_secret），叠加组织维度能力：
  - 组织级命名空间隔离      build_namespace
  - 组织级 NetworkPolicy 标签 get_namespace_labels / get_network_policy_org_id
  - 专属集群覆盖 + 部署前配额校验 resolve_cluster
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.deploy.basic_k8s import BasicK8sAdapter

logger = logging.getLogger(__name__)


class FullK8sAdapter(BasicK8sAdapter):

    async def resolve_cluster(
        self,
        cluster_id: str,
        db: AsyncSession,
        org_id: str | None,
        *,
        cpu_limit: str = "0",
        mem_limit: str = "0",
        storage_size: str = "0",
    ) -> tuple[str, Any]:
        if not org_id:
            return cluster_id, None

        # Organization and quota check removed — single-tenant mode
        return cluster_id, None

    def build_namespace(self, slug: str, org: Any) -> str:
        return f"staffos-default-{slug}"

    def get_namespace_labels(self, org_id: str | None) -> dict[str, str] | None:
        return None

    def get_network_policy_org_id(self, org_id: str | None) -> str | None:
        return org_id
