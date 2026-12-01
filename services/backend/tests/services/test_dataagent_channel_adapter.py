"""DataAgent 的 IM 渠道托管 — DataAgentConfigAdapter 与统一渠道注册表。

渠道配置与 adapter 的运行期状态共用 `adapters.json` 一份文件，所以这里的重点是
**平台只搬运自己那部分**：受管字段全量覆盖，adapter 自己写回来的东西一个不动。
"""

from __future__ import annotations

from app.services.runtime.config_adapter import DataAgentConfigAdapter
from app.services.unified_channel_schema import get_channel_schema


def _adapter() -> DataAgentConfigAdapter:
    return DataAgentConfigAdapter()


# ── 受管渠道 ──────────────────────────────────────────────

def test_supported_channels_are_feishu_and_dingtalk():
    # 微信那个 adapter 连的是「微信对话开放平台」，与注册表里的 wecom
    # （企业微信）不是一回事，没接。
    assert _adapter().supported_channels() == ["feishu", "dingtalk"]


def test_extract_hides_adapter_runtime_state_from_the_ui():
    channels = _adapter().extract_channels({
        "staffos": {"enabled": True, "token": "t"},
        "feishu": {
            "enabled": True, "appId": "cli_x", "appSecret": "s",
            "pairedUsers": [{"userId": "u1", "displayName": "甲", "pairedAt": 1}],
        },
        "serverUrl": "ws://127.0.0.1:3456",
    })

    assert channels == {"feishu": {"enabled": True, "appId": "cli_x", "appSecret": "s"}}


def test_merge_keeps_paired_users_across_a_config_edit():
    """UI 是全量写入。不单独保留的话，改一次任意字段就把已配对用户全抹了。"""
    paired = [{"userId": "u1", "displayName": "甲", "pairedAt": 1}]
    config = {
        "feishu": {"enabled": True, "appId": "old", "appSecret": "s", "pairedUsers": paired},
        "staffos": {"enabled": True},
    }

    merged = _adapter().merge_channels(
        config, {"feishu": {"enabled": True, "appId": "new", "appSecret": "s"}},
    )

    assert merged["feishu"]["appId"] == "new"
    assert merged["feishu"]["pairedUsers"] == paired
    # 保留节不受影响。
    assert merged["staffos"] == {"enabled": True}


def test_merge_drops_paired_users_when_the_channel_is_removed():
    """渠道整个删掉时配对关系跟着走 —— 那才是「解绑」该有的样子。"""
    config = {
        "feishu": {
            "enabled": True, "appId": "a", "appSecret": "s",
            "pairedUsers": [{"userId": "u1", "displayName": "甲", "pairedAt": 1}],
        },
    }

    merged = _adapter().merge_channels(config, {})

    assert "feishu" not in merged


def test_merge_does_not_resurrect_paired_users_for_a_new_channel():
    merged = _adapter().merge_channels(
        {}, {"dingtalk": {"clientId": "ding", "clientSecret": "s"}},
    )

    assert merged["dingtalk"] == {
        "clientId": "ding", "clientSecret": "s", "enabled": True,
    }


def test_merge_leaves_unsupported_channels_alone():
    """微信没接管：平台既不写它，也不该在全量覆盖时把用户配好的抹掉。"""
    config = {"wechat": {"enabled": True, "accountId": "a", "botToken": "b"}}

    merged = _adapter().merge_channels(config, {"feishu": {"appId": "x", "appSecret": "y"}})

    assert merged["wechat"] == {"enabled": True, "accountId": "a", "botToken": "b"}


# ── 字段映射 ──────────────────────────────────────────────

def _runtime_keys(channel: str, runtime: str = "dataagent") -> dict[str, str]:
    """该 runtime 用得上的字段 → 它在引擎配置里的键名。

    `get_channel_schema` 返回全部字段、只标 `applicable`（UI 要把不适用的也列出来
    并置灰），所以这里按 applicable 过滤。
    """
    return {
        f["key"]: f["runtime_key"][runtime]
        for f in get_channel_schema(channel, runtime)
        if f.get("applicable")
    }


def test_feishu_fields_map_to_what_the_engine_actually_reads():
    keys = _runtime_keys("feishu")

    assert keys["appId"] == "appId"
    assert keys["appSecret"] == "appSecret"
    assert keys["encryptKey"] == "encryptKey"
    assert keys["verificationToken"] == "verificationToken"
    # 平台叫 allowFrom，引擎叫 allowedUsers。
    assert keys["allowFrom"] == "allowedUsers"
    assert keys["streamingCard"] == "streamingCard"


def test_dingtalk_fields_map_to_what_the_engine_actually_reads():
    keys = _runtime_keys("dingtalk")

    assert keys["clientId"] == "clientId"
    assert keys["clientSecret"] == "clientSecret"
    assert keys["allowFrom"] == "allowedUsers"
    assert keys["endpoint"] == "endpoint"
    assert keys["permissionCardTemplateId"] == "permissionCardTemplateId"


def test_fields_the_engine_ignores_are_not_offered_for_dataagent():
    """多映射一个就是写进配置文件却不生效，用户配了以为管用。"""
    feishu = _runtime_keys("feishu")
    for key in ("domain", "connectionMode", "dmPolicy", "groupPolicy",
                "requireMention", "topicSessionMode"):
        assert key not in feishu, key

    dingtalk = _runtime_keys("dingtalk")
    for key in ("agentId", "robotCode", "corpId", "dmPolicy", "groupPolicy",
                "messageType"):
        assert key not in dingtalk, key


def test_dataagent_only_fields_stay_out_of_other_runtimes():
    for runtime in ("openclaw", "hermes", "qwenpaw"):
        assert "streamingCard" not in _runtime_keys("feishu", runtime), runtime
        assert "permissionCardTemplateId" not in _runtime_keys("dingtalk", runtime), runtime
