"""Security model for the runtime messaging platform.

Enforces:
  - Workspace isolation: messages, blackboard data, and membership never cross workspaces
  - Agent sandbox integration hooks for ComputeProvider (NetworkPolicy / Docker network)

"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


@dataclass
class SecurityContext:
    user_id: str | None = None
    workspace_id: str = ""
    source_node_id: str = ""
    is_system: bool = False
    roles: list[str] = field(default_factory=list)


async def check_workspace_isolation(
    db: AsyncSession,
    workspace_id: str,
    node_ids: list[str],
) -> tuple[bool, str]:
    """Verify all node_ids belong to the same workspace."""
    if not node_ids:
        return True, "empty"

    from sqlalchemy import func, select

    from app.models.base import not_deleted
    from app.models.node_card import NodeCard

    count_q = await db.execute(
        select(func.count()).select_from(NodeCard).where(
            NodeCard.node_id.in_(node_ids),
            NodeCard.workspace_id == workspace_id,
            not_deleted(NodeCard),
        )
    )
    found = count_q.scalar() or 0
    if found != len(node_ids):
        return False, f"workspace_isolation_violation: expected {len(node_ids)} nodes, found {found}"
    return True, "ok"


# ── 曾经的沙箱网络策略桩（2026-09-05 删除） ────────────────────────────────
#
# 这里原本有 `SandboxPolicy` / `build_k8s_network_policy` /
# `build_docker_network_config` 三个符号，**零调用方**，而且是个陷阱：
#
# - 名字看着像出口策略的构造器，实际生成的 egress 只放了 DNS 53 —— 真接上去
#   会把实例的对外访问整个掐掉（连 LLM 网关都到不了）
# - 它的存在让人以为「出口管控这一层是空的」。实际不是：在跑的是
#   `services/k8s/resource_builder.py` 的 `build_network_policy` +
#   `_build_egress_rules`，由 `deploy_service` 在部署第 8 步下发
#
# 出口白名单（按 `egress_allow_cidrs` 收窄）已经做进那一份里，见 P2-A。
# 域名粒度的 `allowed_hosts` 与出口替换要等出口代理，NetworkPolicy 给不了
# ——它匹配的是 IP，没有 DNS 维度。
