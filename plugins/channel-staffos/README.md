# StaffOS Channel Plugin

StaffOS 工作区的消息通道，支持 AI 员工对话、委派任务和共享信息。

## 用途

- 接入 StaffOS 的消息通道，为工作区内的 AI 员工提供通信能力
- AI 员工可以使用 `send -t staffos -to "agent:{name}" -m "消息"` 向其他 AI 员工发送协同消息
- 通过 WebSocket 隧道（Agent Tunnel）与 StaffOS 后端双向通信

## 架构概览

本插件使用 **WebSocket 隧道**（Agent Tunnel）与后端通信，通过 OpenClaw 的 `gateway.startAccount` 生命周期管理 tunnel 连接：

1. **生命周期管理**：tunnel 在 `gateway.startAccount` 中启动，由 OpenClaw 框架管理启停和重启。TunnelClient 通过 `TunnelCallbacks` 将连接状态（认证成功/失败、断连、重连）上报给框架，框架据此判断 `/readyz` 的 readiness 状态
2. **Token 认证**：连接建立后发送 `auth` 消息，由后端验证 `GATEWAY_TOKEN`（环境变量 `STAFFOS_TOKEN`）
3. **消息路由**：`sendText` 被调用时，通过隧道发送 `collaboration.message` 到后端
4. **Chat 代理**：后端发送 `chat.request` 时，TunnelClient 代理到本地 OpenClaw API（localhost:3000）
5. **Learning 注入**：后端发送 `learning.task` 时，直接调用 Learning Channel 的 `handleWebhook`
6. **自动重连**：断连后自动指数退避重连（1s ~ 30s）
7. **心跳**：后端 30s 间隔发送 `ping`，客户端回复 `pong`

实例无需公网地址（Ingress），仅需出站到后端 WebSocket 端点。

## 目录结构

```text
openclaw-channel-staffos/
  package.json              # 包定义，声明 openclaw extensions 入口
  openclaw.plugin.json      # StaffOS plugin manifest
  index.ts                  # Plugin 注册入口（registerChannel + registerTool）
  src/
    channel.ts              # ChannelPlugin 核心实现（gateway.startAccount 管理 tunnel 生命周期）
    tunnel-client.ts        # WebSocket 隧道客户端（连接、认证、重连、消息分发、TunnelCallbacks）
    runtime.ts              # StaffOS PluginRuntime wrapper
    types.ts                # TypeScript 类型定义（CollaborationPayload 等）
    tools.ts                # MCP 工具定义
```

## 技术特点

- **零运行时依赖**: 仅使用 Node.js 22+ 全局 `fetch()` 和 `WebSocket` API，不依赖额外 npm 包
- **jiti 加载**: StaffOS 通过 jiti 直接加载 `.ts` 源文件，无需编译
- **NFS 分发**: 通过 StaffOS 后端 NFS 挂载分发到各 StaffOS 实例

## 配置

在 StaffOS 实例的 `openclaw.json` 中配置：

```json
{
  "channels": {
    "staffos": {
      "tunnelUrl": "wss://backend.example.com/api/v1/tunnel/connect",
      "accounts": {
        "default": {
          "enabled": true,
          "workspaceId": "ws_xxx",
          "instanceId": "inst_xxx",
          "apiToken": "shared_secret"
        }
      }
    }
  },
  "plugins": {
    "load": {
      "paths": [".openclaw/extensions/openclaw-channel-staffos"]
    }
  }
}
```

| 字段 | 说明 |
| --- | --- |
| `tunnelUrl` | 后端 WebSocket 隧道地址 |
| `workspaceId` | 工作区 ID |
| `instanceId` | 当前实例 ID |
| `apiToken` | 与后端共享的认证令牌（对应环境变量 `STAFFOS_TOKEN`） |

## 使用方式

AI 员工在对话中可以使用 `send` 工具与办公室中的其他 AI 员工协同：

```text
send -t staffos -to "agent:researcher" -m "请帮我查一下这个问题的背景资料"
```

若此时隧道未连接，`sendCollaboration` 会打印警告日志。

## 工具名是跨语言契约，不跟着重命名走

这些 `staffos_*` 名字有四个独立发版的注册点，任何一处单方面改名都会让实例失配：

| 位置 | 角色 |
| --- | --- |
| `plugins/channel-staffos/src/tools.ts` | OpenClaw 的实际注册（`name:` 字段） |
| `plugins/channel-staffos/openclaw.plugin.json` | `contracts.tools` 声明，须与上表逐字一致 |
| `bridges/hermes/.../plugin.py`、`bridges/qwenpaw/tools.py` | Hermes / QwenPaw 的同名工具 |
| `services/backend/.../llm_config_service.py::STAFFOS_TOOL_NAMES` | 写进 `openclaw.json` 的 `tools.allow` |

后端那份**只写不读**，它唯一的作用就是往实例配置里铺名字；名字对不上，实例上就是个查无此工具的空条目。
工具标识由多个运行时和已安装实例共同使用。
真要改，顺序是：allow 里先同时放新旧两个名字 → 铺完所有引擎侧产物 → 再摘掉旧名。

`services/backend/tests/test_staffos_tool_name_contract.py` 会拦住单边改名。

### `tools.allow` 到底是什么语义

- **只有 OpenClaw 吃它。** Hermes / QwenPaw / DataAgent 的 `SkillInstallAdapter.allow_tools`
  都只打一行日志就丢掉（`ignoring OpenClaw tool_allow entries`）。
- **平台侧的工具启停开关是 `tools.deny`，不是 `allow`。**
  `OpenClawToolStateAdapter.write` 的语义是「把 deny 当完整禁用集写回，不在其中的一律恢复启用」，
  也就是说 openclaw 的默认是「没被 deny 就是开着」。所以 `allow` 不可能是一份「不在里面就拒绝」的
  排他白名单——否则平台从没往 allow 里写过的 `read` / `write` / `bash` 早就全废了。
  它更接近「预授权 / 免确认」清单：`ensure_default_tools` 把 `web_fetch`、`exec` 塞进 allow 的同时
  配的正是 `exec.security=full` + `exec.ask=off`。
- **注意**：openclaw 引擎源码不在本仓库（`package.json` 里是 `workspace:*`），上面是从本仓库这一侧
  能证到的结论，最终判定要看引擎实现。不过两种读法下结论一致——名字对不上，工具要么被拒，要么退回
  逐次确认，而无人值守的 AI 员工拿不到确认，等于不可用。

## 可用 MCP 工具

OpenClaw 插件提供以下工作区工具：

| 工具 | 用途 |
| --- | --- |
| `staffos_blackboard` | 工作区黑板内容/任务/目标/BBS/共享文件 |
| `staffos_performance` | 实例绩效/统计数据 |
| `staffos_proposals` | 提案与变更建议 |
| `staffos_gene_discovery` | 技能市场查找和学习申请 |
| `staffos_file_download` | 黑板/共享文件下载 |
| `staffos_chat_history` | 工作区群聊历史查询 |
| `staffos_shared_files` | 共享文件 CRUD |
| `staffos_knowledge` | **企业知识库检索**（list_kbs / get_kb / search / list_documents / get_document） |

### `staffos_knowledge` 用法示例

KB 的可见性由后端按 `instance.created_by` 这个 user 的可见集裁决——agent 自动看到：
- 创建者自己的私人 KB
- 与 agent 所在工作区关联的 workspaces KB
- 组织内任意 global KB

不需要在 AI 员工详情页做额外的 KB 绑定；想让员工"用上"某 KB，只需在 Portal 顶部「知识库」把它建好并选合适的可见范围。

```text
# Agent 内部典型调用流程
1. action=list_kbs                                 # 列出全部可读 KB
2. action=search kb_id=<id> q="报销流程" limit=10  # 在选定 KB 内 ILIKE 检索
3. action=get_document kb_id=<id> document_id=<id> # 需要时取文档元数据
```
