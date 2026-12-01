# 工具权限策略

> 落地于 P1-4（见 Claude Managed Agents 调研与借鉴分析）

## 它解决什么

`TrustPolicy` 是**授予记录**：用户在某次审批弹窗里点了「一直允许」，落一行。
它只答得出「历史上被授予过什么」——**一个从没被触发过的高危工具，在授予记录里什么
都不会留下**。审计与合规要问的是「这个智能体现在被允许做什么」。

两者是配合关系，不是替代：策略说 `always_ask`，`TrustPolicy` 记住用户答应过，
下次就不再问。

## 策略的形状

声明在 `AgentTemplateSpec.tools.permission_policy`
（`app/schemas/agent_template_spec.py`）：

| 字段 | 默认 | 说明 |
|---|---|---|
| `builtin_default` | `always_allow` | 内置工具的默认档 |
| `mcp_default` | **`always_ask`** | MCP 工具的默认档 |
| `configs[]` | `[]` | 按工具名逐条覆盖，压过上面两个默认 |

### 分级的理由

**`mcp_default = always_ask` 是这个特性真正的收益，别顺手改成 allow。**

MCP server 是外部进程。它单方面在 `tools/list` 里多报一个工具，就等于**自己给自己
发了执行权**——没有任何评审环节。内置工具集不一样：它随引擎版本走，是我们审过的。

### 与 `deny` 是两个维度

`TemplateTools.deny` 管「能不能用」，`permission_policy` 管「用之前要不要问人」。
不该合并：被 `deny` 的工具压根不存在，而 `always_ask` 的工具是存在的、可用的，
只是每次要人点头。

## 现读现算，不在实例上存一份

`tool_permissions.policy_for()` 按实例的 `template_slug` 回查模板 spec。策略是模板
配置的派生物，独立存一份就要面对「它和模板不同步了怎么办」——与 P0-1 的配置快照同
一个道理。

取不到模板 / 模板没 spec / spec 里没声明，一律回落到默认值。**默认值本身就是一份
安全策略，不是「没有策略」。**

## 有效权限视图

`GET /instances/{id}/permissions`（viewer 即可，传 `workspace_id` 才带授予记录）。

**内置工具不逐个枚举。** 清单随引擎版本增长，后端没有一份可靠的全集，硬编一份就会
在下次升引擎时悄悄过期。所以内置那一档只报 `default` 与逐条覆盖——「除了这几个，
其余内置工具都按 default 走」本身就是完整的答案。

**MCP 反过来要列。** 它们是这套策略真正要防的面。能列出的是 MCP **server**；具体
工具名要连上 server 后 `tools/list` 才知道，那是运行时的事。

## 执行点：默认是关的

**这一条必须说清楚，否则整个特性会给人错觉。**

安全插件链（`app/services/security/`）此前是 `create_plugins([])` ——硬编码空列表，
没有任何配置来源。`policy_gate` / `approval_channel` / `dlp_scanner` 代码都在，
但 `before_execute` 从来没被调用过。**那种「看起来有、其实没生效」比没有更危险。**

本次把它接到了 `settings.SECURITY_PLUGINS`（JSON 数组）：

```
SECURITY_PLUGINS=[{"id":"approval-channel","enabled":true,"priority":5,"config":{}}]
```

**默认空 = 一个插件都不加载 = 现有行为不变。** 这是刻意的：启用 `approval-channel`
会给每一次工具调用插一道人工闸，是运行时行为的重大改变，该由部署方显式打开，而不是
随一次升级悄悄生效。

`GET /instances/{id}/permissions` 的 `enforced` 字段**如实报告链有没有加载**，界面
在未启用时挂一条「当前只是声明，不拦截调用」。把一份没人执行的策略显示成「已生效」
是这个界面最容易造成的误解。

### 插件里的失败方向

`ApprovalChannelPlugin._resolve_config` 有两处刻意的保守选择：

- `ctx.metadata['source']` 拿不到时**按 `mcp` 算**——未知来源当成需要问是安全的失败
  方向；反过来会让一个来路不明的工具静默获得执行权
- 解析出任何问题一律回落 `always_ask`——这条路上的失败必须是「多问一次」，
  不能是「悄悄放行」

## 接口

| Method | Path | 说明 |
|---|---|---|
| GET | `/instances/{id}/permissions` | 有效权限 + `enforced` 状态（viewer） |

前端在实例编辑面板的「工具权限」页签，只读。
