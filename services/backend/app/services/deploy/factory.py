"""DeploymentAdapter 工厂 — 返回 FullK8sAdapter。"""

from __future__ import annotations

from functools import lru_cache

from app.services.deploy.adapter import DeploymentAdapter
from app.services.deploy.full_k8s import FullK8sAdapter


@lru_cache(maxsize=1)
def get_deploy_adapter() -> DeploymentAdapter:
    return FullK8sAdapter()
