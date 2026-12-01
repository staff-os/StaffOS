# plugins/

OpenClaw 插件目录。

## 目录结构

| 子目录 | 说明 |
|--------|------|
| `channel-staffos/` | 工作区协作通道插件（黑板、任务和消息） |
| `channel-dingtalk/` | 钉钉通道插件（Stream 协议） |
| `channel-learning/` | Learning 通道插件 |
| `security-layer/` | 安全层插件（管道审批、内容审计） |

## 说明

插件通过 OpenClaw 的 plugin loader 加载，需要 `dist/index.cjs` 编译产物。
插件 ID 在各目录的 `openclaw.plugin.json` 中定义，与目录名独立。
