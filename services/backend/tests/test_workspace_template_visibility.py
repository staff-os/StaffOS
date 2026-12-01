"""办公室模板一键部署的前置校验。

原文件覆盖的是「跨组织私有模板一律 403」，去掉组织维度后这条前提不复存在 ——
模板只剩 visibility，org_private 在单租户下等价「本站私有」，对所有登录用户可见。
留下的是仍然成立的一条：cluster_id 指不到任何集群时必须拒绝，不能带着空集群往下跑。
"""

from uuid import uuid4

import pytest

from app.models.user import User
from app.models.workspace_template import WorkspaceTemplate
from app.services.workspace_template_deploy_service import start_workspace_template_deploy
from tests.conftest import TestSessionLocal


@pytest.mark.asyncio
async def test_start_workspace_template_deploy_rejects_unknown_cluster():
    suffix = uuid4().hex[:8]
    user = User(
        id=f"user-deploy-{suffix}",
        name="Deploy User",
        email=f"deploy-{suffix}@example.com",
        username=f"deploy-{suffix}",
        password_hash="x",
    )
    template = WorkspaceTemplate(
        id=f"template-deploy-{suffix}",
        name="Deploy Template",
        description="",
        visibility="org_private",
        created_by=user.id,
        topology_snapshot={"nodes": [], "edges": []},
        blackboard_snapshot={},
        skill_assignments=[],
        agent_specs=[{"display_name": "Agent 1", "runtime": "openclaw", "compute_provider": "k8s"}],
        human_specs=[],
    )

    try:
        async with TestSessionLocal() as db:
            db.add(user)
            await db.commit()
    except Exception:
        pytest.skip("test database unavailable")

    async with TestSessionLocal() as db:
        with pytest.raises(ValueError, match="集群不存在"):
            await start_workspace_template_deploy(
                db,
                template=template,
                workspace_name="Workspace Deploy",
                cluster_id=f"cluster-missing-{suffix}",
                user=user,
            )
