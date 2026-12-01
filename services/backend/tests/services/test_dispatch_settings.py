"""自动建群开关：取值解析与读不到时的落点。

这个开关决定通用助手要不要**自动**拉智能体建群组，默认关。它错在哪一边都不是
小事：错开了会凭空冒出群聊，错关了则是用户点名要组队却没人来。所以「读不出来
按什么走」要有用例钉住，不能靠调用点各自记着。
"""

import pytest

from app.services.dispatch import settings as dispatch_settings


def test_default_is_off():
    """默认不自动建群 —— 拉群对用户是有成本的，平台不替他做这个判断。"""
    assert dispatch_settings.AUTO_GROUP_DEFAULT is False
    assert dispatch_settings.parse_auto_group(None) is False


@pytest.mark.parametrize("raw", ["true", "TRUE", " True ", "1", "yes", "on"])
def test_truthy_values_turn_it_on(raw):
    assert dispatch_settings.parse_auto_group(raw) is True


@pytest.mark.parametrize("raw", ["false", "FALSE", " False ", "0", "no", "off"])
def test_falsy_values_turn_it_off(raw):
    assert dispatch_settings.parse_auto_group(raw) is False


@pytest.mark.parametrize("raw", ["", "  ", "ture", "enabled", "维基"])
def test_unrecognised_values_fall_back_to_the_default(raw):
    """拼错的配置项不该悄悄打开一个有副作用的行为。"""
    assert dispatch_settings.parse_auto_group(raw) is False


async def test_read_failure_falls_back_to_the_default(monkeypatch):
    """读配置炸了不能把用户这句话挡回去 —— 按默认走，落点是通用助手自己做。"""
    async def _boom(*args, **kwargs):
        raise RuntimeError("db is down")

    monkeypatch.setattr(dispatch_settings.config_service, "get_config", _boom)
    assert await dispatch_settings.auto_group_enabled(None) is False


async def test_reads_the_stored_value(monkeypatch):
    async def _stored(key, db):
        assert key == dispatch_settings.AUTO_GROUP_KEY
        return "true"

    monkeypatch.setattr(dispatch_settings.config_service, "get_config", _stored)
    assert await dispatch_settings.auto_group_enabled(None) is True
