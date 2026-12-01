"""Unified Channel Schema Registry — canonical channel definitions with per-runtime field mapping."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class FieldDef:
    key: str
    label: str
    type: str  # "string" | "password" | "boolean" | "select" | "string_list" | "number"
    required: bool = False
    placeholder: str = ""
    default: str | bool | int | None = None
    options: tuple[dict, ...] = ()
    runtime_key: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ChannelDefinition:
    label: str
    supported_runtimes: tuple[str, ...]
    fields: tuple[FieldDef, ...]
    order: int = 999
    adapter_runtimes: tuple[str, ...] = ()


UNIFIED_CHANNEL_REGISTRY: dict[str, ChannelDefinition] = {

    # ── Feishu / 飞书 ────────────────────────────────────────
    "feishu": ChannelDefinition(
        label="Feishu / 飞书",
        supported_runtimes=("openclaw", "hermes", "qwenpaw", "dataagent"),
        order=35,
        fields=(
            FieldDef(
                key="appId", label="App ID", type="string", required=True,
                placeholder="cli_xxxx",
                runtime_key={
                    "openclaw": "appId",
                    "hermes": "extra.app_id", "qwenpaw": "app_id",
                    "dataagent": "appId",
                },
            ),
            FieldDef(
                key="appSecret", label="App Secret", type="password", required=True,
                placeholder="飞书应用的 App Secret",
                runtime_key={
                    "openclaw": "appSecret",
                    "hermes": "extra.app_secret", "qwenpaw": "app_secret",
                    "dataagent": "appSecret",
                },
            ),
            FieldDef(
                key="domain", label="Domain（域名）", type="select", required=False,
                default="feishu",
                options=(
                    {"value": "feishu", "label": "feishu（飞书国内）"},
                    {"value": "lark", "label": "lark（海外 Lark）"},
                ),
                runtime_key={"openclaw": "domain", "hermes": "extra.domain", "qwenpaw": "domain"},
            ),
            FieldDef(
                key="connectionMode", label="Connection Mode（连接方式）", type="select",
                required=False, default="websocket",
                options=(
                    {"value": "websocket", "label": "WebSocket（长连接，推荐）"},
                    {"value": "webhook", "label": "Webhook（需公网回调）"},
                ),
                runtime_key={"openclaw": "connectionMode", "hermes": "extra.connection_mode"},
            ),
            FieldDef(
                key="allowFrom", label="Allow From（允许列表）", type="string_list",
                required=False,
                runtime_key={
                    "openclaw": "allowFrom", "qwenpaw": "allow_from",
                    # DataAgent 的白名单是「谁能用这个机器人」。**空不等于放开**：
                    # allowedUsers 与 pairedUsers 都空时一律拒绝，用户得先在 IM 里
                    # 用配对码配对（adapters/common/pairing.ts 的 isPaired）。
                    # 这与 openclaw / qwenpaw 那边「空即不限制」的语义相反。
                    "dataagent": "allowedUsers",
                },
            ),
            FieldDef(
                key="dmPolicy", label="DM Policy（私聊策略）", type="select",
                required=False, default="open",
                options=(
                    {"value": "open", "label": "open（所有人可用）"},
                    {"value": "pairing", "label": "pairing（需配对）"},
                    {"value": "allowlist", "label": "allowlist（白名单）"},
                ),
                runtime_key={"openclaw": "dmPolicy"},
            ),
            FieldDef(
                key="groupPolicy", label="Group Policy（群聊策略）", type="select",
                required=False, default="open",
                options=(
                    {"value": "open", "label": "open（开放）"},
                    {"value": "mention", "label": "mention（需@提及）"},
                    {"value": "allowlist", "label": "allowlist（白名单）"},
                    {"value": "disabled", "label": "disabled（禁用群聊）"},
                ),
                runtime_key={
                    "openclaw": "groupPolicy",
                    "hermes": "extra.default_group_policy",
                },
            ),
            FieldDef(
                key="requireMention", label="Require Mention（需@提及）", type="boolean",
                required=False, default=False,
                runtime_key={"openclaw": "requireMention"},
            ),
            FieldDef(
                key="topicSessionMode", label="Topic Session Mode（话题模式）",
                type="select", required=False, default="disabled",
                options=(
                    {"value": "disabled", "label": "disabled"},
                    {"value": "enabled", "label": "enabled"},
                ),
                runtime_key={"openclaw": "topicSessionMode"},
            ),
            FieldDef(
                key="encryptKey", label="Encrypt Key（事件加密密钥）", type="password",
                required=False, placeholder="可选，Webhook 模式下使用",
                runtime_key={
                    "openclaw": "encryptKey", "qwenpaw": "encrypt_key",
                    "dataagent": "encryptKey",
                },
            ),
            FieldDef(
                key="verificationToken", label="Verification Token（验证令牌）",
                type="password", required=False, placeholder="可选，Webhook 模式下使用",
                runtime_key={
                    "openclaw": "verificationToken",
                    "qwenpaw": "verification_token",
                    "dataagent": "verificationToken",
                },
            ),
            FieldDef(
                key="streamingCard", label="Streaming Card（流式卡片）", type="boolean",
                required=False, default=False,
                # DataAgent 独有：开了之后回复以飞书卡片逐步刷新，而不是等整段
                # 生成完再发一条（adapters/feishu/streaming-card.ts）。
                runtime_key={"dataagent": "streamingCard"},
            ),
        ),
    ),

    # ── Telegram ─────────────────────────────────────────────
    "telegram": ChannelDefinition(
        label="Telegram",
        supported_runtimes=("openclaw", "hermes", "qwenpaw"),
        order=45,
        fields=(
            FieldDef(
                key="botToken", label="Bot Token", type="password", required=True,
                placeholder="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
                runtime_key={
                    "openclaw": "botToken",
                    "hermes": "token", "qwenpaw": "bot_token",
                },
            ),
            FieldDef(
                key="allowFrom", label="Allow From（允许列表）", type="string_list",
                required=False,
                runtime_key={"qwenpaw": "allow_from"},
            ),
            FieldDef(
                key="groupPolicy", label="Group Policy（群聊策略）", type="select",
                required=False, default="mention",
                options=(
                    {"value": "open", "label": "open（开放）"},
                    {"value": "mention", "label": "mention（需@提及）"},
                ),
                runtime_key={"hermes": "extra.require_mention"},
            ),
            FieldDef(
                key="proxy", label="Proxy（代理地址）", type="string",
                required=False, placeholder="socks5://127.0.0.1:1080",
                runtime_key={"qwenpaw": "http_proxy"},
            ),
        ),
    ),

    # ── Discord ──────────────────────────────────────────────
    "discord": ChannelDefinition(
        label="Discord",
        supported_runtimes=("openclaw", "hermes", "qwenpaw"),
        order=50,
        fields=(
            FieldDef(
                key="token", label="Bot Token", type="password", required=True,
                placeholder="Discord Bot Token",
                runtime_key={
                    "openclaw": "token",
                    "hermes": "token", "qwenpaw": "bot_token",
                },
            ),
            FieldDef(
                key="allowFrom", label="Allow From（允许列表）", type="string_list",
                required=False,
                runtime_key={"qwenpaw": "allow_from"},
            ),
            FieldDef(
                key="groupPolicy", label="Group Policy（群聊策略）", type="select",
                required=False, default="mention",
                options=(
                    {"value": "mention", "label": "mention（需@提及）"},
                    {"value": "open", "label": "open（开放）"},
                ),
                runtime_key={"hermes": "extra.require_mention"},
            ),
        ),
    ),

    # ── Slack ────────────────────────────────────────────────
    "slack": ChannelDefinition(
        label="Slack",
        supported_runtimes=("openclaw",),
        order=40,
        fields=(
            FieldDef(
                key="botToken", label="Bot Token", type="password", required=True,
                placeholder="xoxb-xxxx",
                runtime_key={"openclaw": "botToken"},
            ),
            FieldDef(
                key="appToken", label="App Token", type="password", required=True,
                placeholder="xapp-xxxx",
                runtime_key={"openclaw": "appToken"},
            ),
        ),
    ),

    # ── DingTalk / 钉钉 ─────────────────────────────────────
    "dingtalk": ChannelDefinition(
        label="DingTalk / 钉钉",
        supported_runtimes=("openclaw", "hermes", "qwenpaw", "dataagent"),
        order=36,
        fields=(
            FieldDef(
                key="clientId", label="Client ID（应用凭证）", type="string", required=True,
                placeholder="dingxxxxxxx",
                runtime_key={
                    "openclaw": "clientId",
                    "hermes": "extra.client_id", "qwenpaw": "client_id",
                    "dataagent": "clientId",
                },
            ),
            FieldDef(
                key="clientSecret", label="Client Secret（应用密钥）", type="password",
                required=True, placeholder="钉钉应用的 Client Secret",
                runtime_key={
                    "openclaw": "clientSecret",
                    "hermes": "extra.client_secret", "qwenpaw": "client_secret",
                    "dataagent": "clientSecret",
                },
            ),
            FieldDef(
                key="agentId", label="Agent ID（机器人 ID）", type="string", required=False,
                placeholder="可选，用于主动发消息",
                runtime_key={"openclaw": "agentId"},
            ),
            FieldDef(
                key="robotCode", label="Robot Code（机器人编码）", type="string",
                required=False, placeholder="通常与 Client ID 相同",
                runtime_key={"openclaw": "robotCode", "qwenpaw": "robot_code"},
            ),
            FieldDef(
                key="corpId", label="Corp ID（企业 ID）", type="string", required=False,
                placeholder="可选",
                runtime_key={"openclaw": "corpId"},
            ),
            FieldDef(
                key="allowFrom", label="Allow From（允许列表）", type="string_list",
                required=False,
                runtime_key={
                    "qwenpaw": "allow_from",
                    # 同飞书：DataAgent 侧空不等于放开，见 feishu.allowFrom 的说明。
                    "dataagent": "allowedUsers",
                },
            ),
            FieldDef(
                key="dmPolicy", label="DM Policy（私聊策略）", type="select",
                required=False, default="open",
                options=(
                    {"value": "open", "label": "open（所有人可用）"},
                    {"value": "allowFrom", "label": "allowFrom（白名单）"},
                ),
                runtime_key={"openclaw": "dmPolicy"},
            ),
            FieldDef(
                key="groupPolicy", label="Group Policy（群聊策略）", type="select",
                required=False, default="mention",
                options=(
                    {"value": "mention", "label": "mention（需@提及）"},
                    {"value": "open", "label": "open（开放）"},
                    {"value": "allowlist", "label": "allowlist（白名单）"},
                    {"value": "disabled", "label": "disabled（禁用群聊）"},
                ),
                runtime_key={"openclaw": "groupPolicy"},
            ),
            FieldDef(
                key="messageType", label="Message Type（消息格式）", type="select",
                required=False, default="markdown",
                options=(
                    {"value": "markdown", "label": "Markdown"},
                    {"value": "card", "label": "Card（交互卡片）"},
                ),
                runtime_key={"openclaw": "messageType"},
            ),
            FieldDef(
                key="permissionCardTemplateId", label="Permission Card Template ID（审批卡模板）",
                type="string", required=False,
                placeholder="可选，不填则审批以纯文本发出",
                # DataAgent 独有：工具审批在钉钉里以交互卡片发出，需要预先在钉钉
                # 后台建一个卡片模板（adapters/dingtalk/index.ts）。
                runtime_key={"dataagent": "permissionCardTemplateId"},
            ),
            FieldDef(
                key="endpoint", label="Endpoint（接入点）", type="string", required=False,
                default="https://api.dingtalk.com",
                placeholder="https://api.dingtalk.com",
                runtime_key={"dataagent": "endpoint"},
            ),
        ),
    ),

    # ── WeCom / 企业微信 ─────────────────────────────────────
    "wecom": ChannelDefinition(
        label="WeCom / 企业微信（腾讯官方）",
        supported_runtimes=("openclaw",),
        order=37,
        fields=(
            FieldDef(
                key="botId", label="Bot ID（机器人标识）", type="string", required=True,
                placeholder="企业微信机器人 BotID",
                runtime_key={"openclaw": "botId"},
            ),
            FieldDef(
                key="secret", label="Secret（长连接密钥）", type="password", required=True,
                placeholder="企业微信长连接专用 Secret",
                runtime_key={"openclaw": "secret"},
            ),
            FieldDef(
                key="websocketUrl", label="WebSocket URL", type="string", required=False,
                default="wss://openws.work.weixin.qq.com",
                placeholder="wss://openws.work.weixin.qq.com",
                runtime_key={"openclaw": "websocketUrl"},
            ),
            FieldDef(
                key="dmPolicy", label="DM Policy（私聊策略）", type="select",
                required=False, default="open",
                options=(
                    {"value": "open", "label": "open（所有人可用）"},
                    {"value": "pairing", "label": "pairing（需配对）"},
                    {"value": "allowlist", "label": "allowlist（白名单）"},
                    {"value": "disabled", "label": "disabled（禁用）"},
                ),
                runtime_key={"openclaw": "dmPolicy"},
            ),
            FieldDef(
                key="groupPolicy", label="Group Policy（群聊策略）", type="select",
                required=False, default="open",
                options=(
                    {"value": "open", "label": "open（开放）"},
                    {"value": "allowlist", "label": "allowlist（白名单）"},
                    {"value": "disabled", "label": "disabled（禁用群聊）"},
                ),
                runtime_key={"openclaw": "groupPolicy"},
            ),
            FieldDef(
                key="allowFrom", label="Allow From（DM 白名单）", type="string_list",
                required=False,
                runtime_key={"openclaw": "allowFrom"},
            ),
            FieldDef(
                key="groupAllowFrom", label="Group Allow From（群聊白名单）",
                type="string_list", required=False,
                runtime_key={"openclaw": "groupAllowFrom"},
            ),
        ),
    ),
}


def get_channel_schema(
    channel_id: str,
    runtime_id: str | None = None,
) -> list[dict] | None:
    """Return schema fields for a channel, optionally filtered by runtime.

    If runtime_id is given, only fields that apply to that runtime are returned
    and each field dict includes ``applicable: bool`` for UI rendering.
    """
    defn = UNIFIED_CHANNEL_REGISTRY.get(channel_id)
    if defn is None:
        return None

    result: list[dict] = []
    for f in defn.fields:
        entry: dict = {
            "key": f.key,
            "label": f.label,
            "type": f.type,
            "required": f.required,
        }
        if f.placeholder:
            entry["placeholder"] = f.placeholder
        if f.default is not None:
            entry["default"] = f.default
        if f.options:
            entry["options"] = list(f.options)
        if f.runtime_key:
            entry["runtime_key"] = f.runtime_key

        if runtime_id:
            entry["applicable"] = runtime_id in f.runtime_key
        result.append(entry)
    return result


def get_legacy_channel_schemas() -> dict[str, list[dict]]:
    """Generate a backward-compatible CHANNEL_SCHEMAS dict from the unified registry.

    Used by API endpoints that still expect the old format.
    """
    result: dict[str, list[dict]] = {}
    for channel_id, defn in UNIFIED_CHANNEL_REGISTRY.items():
        fields = []
        for f in defn.fields:
            if "openclaw" not in f.runtime_key:
                continue
            entry: dict = {
                "key": f.key,
                "label": f.label,
                "type": f.type,
                "required": f.required,
            }
            if f.placeholder:
                entry["placeholder"] = f.placeholder
            if f.default is not None:
                entry["default"] = f.default
            if f.options:
                entry["options"] = list(f.options)
            fields.append(entry)
        if fields:
            result[channel_id] = fields
    return result
