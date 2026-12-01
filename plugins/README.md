# plugins/

OpenClaw 插件目录。插件 ID 在各目录的 `openclaw.plugin.json` 中定义，与目录名无关。

## 目录结构

| 子目录 | 插件 ID | 说明 |
|--------|---------|------|
| `channel-staffos/` | `staffos` | 工作区协作通道（黑板、任务和消息），见其 README |
| `channel-dingtalk/` | `dingtalk` | 钉钉通道（Stream 协议），见其 README |
| `channel-learning/` | `learning` | 技能学习与创建任务通道，见其 README |
| `channel-wecom-official/` | — | 官方企业微信插件的内置封装，当前只有包描述 |
| `security-layer/` | `security-layer` | 工具执行安全管道（审批、内容审计），见其 README |

## 加载与下发

- 通道插件由 OpenClaw 的 plugin loader 加载，需要 `dist/index.cjs` 编译产物。后端按 [llm_config_service.py](../services/backend/app/services/llm_config_service.py) 中的 `PLUGIN_FILES`、`LEARNING_PLUGIN_FILES`、`DINGTALK_PLUGIN_FILES` 清单把文件下发到实例。插件增删文件时同步更新这些清单。
- 安全层插件在构建 OpenClaw 安全层镜像时打进镜像，见[引擎镜像构建](../artifacts/README.md#安全层镜像)。

其他引擎（Hermes、QwenPaw、DataAgent）的接入代码在 [bridges/](../bridges/README.md)。
