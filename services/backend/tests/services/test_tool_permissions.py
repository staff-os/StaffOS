"""有效工具权限：按来源分档的默认值、逐条覆盖、以及「有没有人执行」。"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.instance import Instance
from app.models.instance_mcp_server import InstanceMcpServer
from app.models.instance_template import InstanceTemplate
from app.models.trust_policy import TrustPolicy
from app.models.workspace import Workspace
from app.schemas.agent_template_spec import (
    ToolPermissionPolicy,
    ToolPermissionRule,
)
from app.services import tool_permissions as tp

# ── 按来源分档 ──────────────────────────────────────────────

def test_builtin_defaults_to_allow():
    """内置工具集随引擎版本走，是我们审过的。"""
    p = ToolPermissionPolicy()
    assert tp.resolve_config(p, "bash", tp.SOURCE_BUILTIN) == tp.ALWAYS_ALLOW


def test_mcp_defaults_to_ask():
    """这条是整个特性真正的收益，别顺手改成 allow。

    MCP server 是外部进程，它单方面在 tools/list 里多报一个工具，就等于自己给
    自己发了执行权。
    """
    p = ToolPermissionPolicy()
    assert tp.resolve_config(p, "github_create_pr", tp.SOURCE_MCP) == tp.ALWAYS_ASK


def test_override_beats_source_default():
    p = ToolPermissionPolicy(configs=[
        ToolPermissionRule(tool_name="github_read", config="always_allow"),
        ToolPermissionRule(tool_name="bash", config="always_ask"),
    ])
    assert tp.resolve_config(p, "github_read", tp.SOURCE_MCP) == tp.ALWAYS_ALLOW
    assert tp.resolve_config(p, "bash", tp.SOURCE_BUILTIN) == tp.ALWAYS_ASK


def test_unlisted_tool_falls_back_to_source_default():
    p = ToolPermissionPolicy(configs=[
        ToolPermissionRule(tool_name="only_this", config="always_allow"),
    ])
    assert tp.resolve_config(p, "something_else", tp.SOURCE_MCP) == tp.ALWAYS_ASK


def test_defaults_can_be_flipped_per_template():
    p = ToolPermissionPolicy(builtin_default="always_ask", mcp_default="always_allow")
    assert tp.resolve_config(p, "bash", tp.SOURCE_BUILTIN) == tp.ALWAYS_ASK
    assert tp.resolve_config(p, "x", tp.SOURCE_MCP) == tp.ALWAYS_ALLOW


# ── 策略来源 ────────────────────────────────────────────────

async def test_policy_defaults_without_a_template(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """取不到模板不等于没有策略：默认值本身就是一份安全策略。"""
    test_instance_fixture.template_slug = None
    p = await tp.policy_for(db_session, test_instance_fixture)
    assert p.builtin_default == tp.ALWAYS_ALLOW
    assert p.mcp_default == tp.ALWAYS_ASK


async def test_policy_read_from_template_spec(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    db_session.add(InstanceTemplate(
        slug="finance", name="财务", version="1.0.0",
        spec={
            "slug": "finance",
            "identity": {"name": "财务"},
            "tools": {
                "deny": [],
                "permission_policy": {
                    "builtin_default": "always_ask",
                    "configs": [{"tool_name": "read_file", "config": "always_allow"}],
                },
            },
        },
    ))
    test_instance_fixture.template_slug = "finance"
    await db_session.commit()

    p = await tp.policy_for(db_session, test_instance_fixture)
    assert p.builtin_default == tp.ALWAYS_ASK
    # 没声明的那一半仍取默认
    assert p.mcp_default == tp.ALWAYS_ASK
    assert tp.resolve_config(p, "read_file", tp.SOURCE_BUILTIN) == tp.ALWAYS_ALLOW


async def test_broken_spec_falls_back_to_defaults(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """模板 spec 是可编辑的 JSON，坏了不该让「查一下权限」整个失败。"""
    db_session.add(InstanceTemplate(
        slug="broken", name="坏的", version="1.0.0", spec={"tools": "not-an-object"},
    ))
    test_instance_fixture.template_slug = "broken"
    await db_session.commit()

    p = await tp.policy_for(db_session, test_instance_fixture)
    assert p.mcp_default == tp.ALWAYS_ASK


# ── 有效权限视图 ────────────────────────────────────────────

async def test_effective_lists_mcp_servers_not_builtin_tools(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """内置工具清单随引擎版本增长，后端硬编一份就会在下次升级时悄悄过期。"""
    db_session.add(InstanceMcpServer(
        instance_id=test_instance_fixture.id,
        name="github", transport="stdio", command="npx",
    ))
    await db_session.commit()

    data = await tp.effective_permissions(db_session, test_instance_fixture)
    assert data["builtin"]["default"] == tp.ALWAYS_ALLOW
    assert "note" in data["builtin"]
    assert [s["name"] for s in data["mcp"]["servers"]] == ["github"]
    assert data["mcp"]["servers"][0]["config"] == tp.ALWAYS_ASK


async def test_effective_reports_granted_always(
    db_session: AsyncSession, test_instance_fixture: Instance,
    test_workspace_fixture: Workspace, test_user_fixture,
):
    """策略说要问，TrustPolicy 记住用户选了一直允许 —— 两者配合，不是替代。"""
    db_session.add(TrustPolicy(
        workspace_id=test_workspace_fixture.id,
        agent_instance_id=test_instance_fixture.id,
        action_type="tool:github_read",
        granted_by=test_user_fixture.id,
        grant_type="always",
    ))
    await db_session.commit()

    data = await tp.effective_permissions(
        db_session, test_instance_fixture,
        workspace_id=test_workspace_fixture.id,
    )
    assert data["granted_always"] == ["github_read"]


async def test_granted_needs_a_workspace(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """授予是 workspace 维度的，不传就别报一个跨工作区的结果。"""
    data = await tp.effective_permissions(db_session, test_instance_fixture)
    assert data["granted_always"] == []


# ── 有没有人执行 ────────────────────────────────────────────

def test_enforced_reports_false_when_no_plugins(monkeypatch):
    """把一份没人执行的策略显示成「已生效」是这个界面最容易造成的误解。"""
    from app.core.config import settings

    monkeypatch.setattr(settings, "SECURITY_PLUGINS", "", raising=False)
    assert tp._enforcement_state(Instance(runtime="openclaw"))["active"] is False


def test_empty_json_array_still_counts_as_inactive(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "SECURITY_PLUGINS", "[]", raising=False)
    assert tp._enforcement_state(Instance(runtime="openclaw"))["active"] is False


def test_enforced_true_when_configured(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(
        settings, "SECURITY_PLUGINS",
        '[{"id":"approval-channel","enabled":true}]', raising=False,
    )
    assert tp._enforcement_state(Instance(runtime="openclaw"))["active"] is True


@pytest.mark.parametrize("value", ["", "   ", "[]", "  []  "])
def test_inactive_variants(monkeypatch, value):
    from app.core.config import settings

    monkeypatch.setattr(settings, "SECURITY_PLUGINS", value, raising=False)
    assert tp._enforcement_state(Instance(runtime="openclaw"))["active"] is False


def _with_policy_capable_engine(monkeypatch, runtime: str) -> None:
    """让 ``runtime`` 的工具适配器实现策略下发。内置引擎目前都没有实现，用替身验证。"""
    from app.services.runtime import tool_state_adapter as tsa

    class _PolicyAdapter(tsa._NoopToolStateAdapter):
        async def write_permission_policy(self, fs, always_ask, always_allow) -> bool:
            return True

    real = tsa.tool_state_adapter_for
    monkeypatch.setattr(
        tsa, "tool_state_adapter_for",
        lambda rt, agent_key=None: _PolicyAdapter() if rt == runtime else real(rt, agent_key),
    )


def test_engine_enforcement_counts_without_the_platform_chain(monkeypatch):
    """引擎自己执行策略时，enforced 不该报「没人执行」。

    引擎那条路比平台链多管一块：引擎内部发起的调用（子智能体、引擎自带的定时任务）
    根本不经过平台，只有它拦得住。
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "SECURITY_PLUGINS", "", raising=False)
    _with_policy_capable_engine(monkeypatch, "policy-engine")
    state = tp._enforcement_state(Instance(runtime="policy-engine"))
    assert state["active"] is True
    assert state["engine"] is True and state["platform_chain"] is False


# ── 下发给引擎执行 ──────────────────────────────────────────

def test_engine_enforcement_is_per_runtime(monkeypatch):
    """问的是适配器有没有实现策略下发，不是按引擎名判断。"""
    _with_policy_capable_engine(monkeypatch, "policy-engine")
    assert tp.engine_enforces_policy(Instance(runtime="policy-engine")) is True
    assert tp.engine_enforces_policy(Instance(runtime="openclaw")) is False
    assert tp.engine_enforces_policy(Instance(runtime="qwenpaw")) is False


async def test_engine_rules_split_overrides_by_config(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    db_session.add(InstanceTemplate(
        slug="t-split", name="分流", version="1.0.0",
        spec={"slug": "t-split", "identity": {"name": "分流"}, "tools": {"permission_policy": {
            "configs": [
                {"tool_name": "Write", "config": "always_ask"},
                {"tool_name": "Read", "config": "always_allow"},
            ],
        }}},
    ))
    test_instance_fixture.template_slug = "t-split"
    await db_session.commit()

    ask, allow = await tp.engine_policy_rules(db_session, test_instance_fixture)
    assert ask == ["Write"] and allow == ["Read"]


async def test_engine_rules_put_mcp_servers_behind_a_server_level_rule(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """mcp_default = always_ask 真正落地的地方。

    MCP server 是外部进程，在 tools/list 里多报一个工具就等于自己给自己发了执行权，
    逐 server 挂一条 ask 才拦得住。引擎认 mcp__<server> 这种 server 级规则。
    """
    db_session.add(InstanceMcpServer(
        instance_id=test_instance_fixture.id,
        name="github", transport="stdio", command="npx",
    ))
    await db_session.commit()

    ask, allow = await tp.engine_policy_rules(db_session, test_instance_fixture)
    assert ask == ["mcp__github"] and allow == []


async def test_engine_rules_do_not_duplicate_an_overridden_server(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    db_session.add(InstanceTemplate(
        slug="t-srv", name="覆盖", version="1.0.0",
        spec={"slug": "t-srv", "identity": {"name": "覆盖"}, "tools": {"permission_policy": {
            "configs": [{"tool_name": "github", "config": "always_allow"}],
        }}},
    ))
    db_session.add(InstanceMcpServer(
        instance_id=test_instance_fixture.id,
        name="github", transport="stdio", command="npx",
    ))
    test_instance_fixture.template_slug = "t-srv"
    await db_session.commit()

    ask, allow = await tp.engine_policy_rules(db_session, test_instance_fixture)
    assert ask == [] and allow == ["github"]


async def test_engine_rules_omit_source_defaults(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """按来源的默认值下发不了：引擎侧要表达「其余的一律怎样」就得枚举内置工具全集，
    而那份全集随引擎版本增长，后端拿不到可靠的一份。默认档位由会话的权限模式表达。
    """
    db_session.add(InstanceTemplate(
        slug="t-def", name="默认", version="1.0.0",
        spec={"slug": "t-def", "identity": {"name": "默认"}, "tools": {"permission_policy": {
            "builtin_default": "always_ask",
        }}},
    ))
    test_instance_fixture.template_slug = "t-def"
    await db_session.commit()

    ask, allow = await tp.engine_policy_rules(db_session, test_instance_fixture)
    assert ask == [] and allow == []


async def test_sync_reports_false_for_engines_without_a_config_slot(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    class _FS:
        async def read_text(self, path): return None
        async def write_text(self, path, content): pass

    test_instance_fixture.runtime = "openclaw"
    await db_session.commit()
    assert await tp.sync_policy_to_engine(
        db_session, test_instance_fixture, _FS(),
    ) is False
