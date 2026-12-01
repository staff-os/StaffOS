"""通用助手把活转交给**群外**同事时，人要先被拉进群。

不这么做的话，``_extract_mentions`` 只在群成员里找名字，转交就静悄悄断在那儿：
用户看到助手说「已交给 X」，然后没有下文，群里也不会多出一个人。
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.services.tunnel import adapter


class _Result:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _FakeSession:
    """够 _recruit_outside_mentions 跑完的假 session（只查群主）。"""

    def __init__(self, owner_id="user-1"):
        self._owner_id = owner_id

    async def execute(self, *_a, **_kw):
        return _Result(self._owner_id)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False


def _patch_session(owner_id="user-1"):
    return patch(
        "app.core.deps.async_session_factory",
        lambda: _FakeSession(owner_id),
    )


ROSTER = [
    {"id": "inst-law", "name": "法务顾问", "description": "", "skills": [], "online": True},
    {"id": "inst-mkt", "name": "市场分析师", "description": "", "skills": [], "online": True},
]


@pytest.mark.asyncio
async def test_outsider_is_recruited_then_becomes_a_normal_mention():
    invite = AsyncMock(return_value=True)
    with (
        _patch_session(),
        patch(
            "app.services.workspace_service.list_recruitable_agents",
            AsyncMock(return_value=ROSTER),
        ),
        patch("app.services.workspace_service.invite_agent_idempotent", invite),
    ):
        out = await adapter._recruit_outside_mentions(
            "ws-1", "这块合规风险 @法务顾问 你来看一下",
            self_name="通用助手", exclude_names=None,
        )

    assert out == [{"type": "agent", "id": "inst-law", "name": "法务顾问"}]
    assert invite.await_args.args[1:] == ("ws-1", "inst-law", "user-1")


@pytest.mark.asyncio
async def test_no_delivery_when_the_recruit_failed():
    # 人没拉进来就别派活：他不在群里，投递过去也落不到这个群的上下文。
    with (
        _patch_session(),
        patch(
            "app.services.workspace_service.list_recruitable_agents",
            AsyncMock(return_value=ROSTER),
        ),
        patch(
            "app.services.workspace_service.invite_agent_idempotent",
            AsyncMock(return_value=False),
        ),
    ):
        out = await adapter._recruit_outside_mentions(
            "ws-1", "@法务顾问 看一下", self_name="通用助手", exclude_names=None,
        )

    assert out == []


@pytest.mark.asyncio
async def test_names_not_on_the_roster_are_ignored():
    invite = AsyncMock(return_value=True)
    with (
        _patch_session(),
        patch(
            "app.services.workspace_service.list_recruitable_agents",
            AsyncMock(return_value=ROSTER),
        ),
        patch("app.services.workspace_service.invite_agent_idempotent", invite),
    ):
        out = await adapter._recruit_outside_mentions(
            "ws-1", "@某个不存在的人 帮个忙", self_name="通用助手", exclude_names=None,
        )

    assert out == []
    invite.assert_not_awaited()


@pytest.mark.asyncio
async def test_self_and_upstream_sender_are_never_recruited():
    # 「@通用助手 收到」这类客套话不该把人拽进群，更不该派活回给上游发起人。
    roster = ROSTER + [{"id": "inst-self", "name": "通用助手"}]
    invite = AsyncMock(return_value=True)
    with (
        _patch_session(),
        patch(
            "app.services.workspace_service.list_recruitable_agents",
            AsyncMock(return_value=roster),
        ),
        patch("app.services.workspace_service.invite_agent_idempotent", invite),
    ):
        out = await adapter._recruit_outside_mentions(
            "ws-1", "@通用助手 收到，@市场分析师 我这就转给你",
            self_name="通用助手", exclude_names=["市场分析师"],
        )

    assert out == []
    invite.assert_not_awaited()


@pytest.mark.asyncio
async def test_ownerless_workspace_recruits_nobody():
    # 拉人要记在某个人名下；查不到群主就什么都不做，别把 add_agent 喂空 user_id。
    invite = AsyncMock(return_value=True)
    with (
        _patch_session(owner_id=None),
        patch(
            "app.services.workspace_service.list_recruitable_agents",
            AsyncMock(return_value=ROSTER),
        ),
        patch("app.services.workspace_service.invite_agent_idempotent", invite),
    ):
        out = await adapter._recruit_outside_mentions(
            "ws-1", "@法务顾问 看一下", self_name="通用助手", exclude_names=None,
        )

    assert out == []
    invite.assert_not_awaited()


def test_only_the_general_assistant_may_recruit():
    # 普通员工随口 @ 一个组织内的名字就能把人拽进群，边界太松。
    from app.services.builtin_agents import GENERAL_ASSISTANT_TEMPLATE_SLUG

    assistant = SimpleNamespace(
        is_builtin=True, template_slug=GENERAL_ASSISTANT_TEMPLATE_SLUG,
    )
    staff = SimpleNamespace(is_builtin=False, template_slug="data_analyst")
    other_builtin = SimpleNamespace(is_builtin=True, template_slug="scheduler")

    assert adapter._is_general_assistant(assistant)
    assert not adapter._is_general_assistant(staff)
    assert not adapter._is_general_assistant(other_builtin)
