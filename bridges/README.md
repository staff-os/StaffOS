# bridges/

桥接代码目录：把非 OpenClaw 引擎接入平台的 WebSocket 隧道，让工作台能与这些引擎对话。OpenClaw 通过 [plugins/](../plugins/README.md) 中的通道插件接入。

## 目录结构

| 子目录 | 引擎 | 形态 | 说明 |
|--------|------|------|------|
| `dataagent/` | DataAgent | TypeScript（Bun）IM Adapter，包名 `dataagent-staffos-bridge` | 事件映射、审批、用量与优雅退出，见其 README |
| `hermes/` | Hermes | Python 包，CLI 入口 `hermes-staffos-bridge`（`pyproject.toml` 定义） | 随 Hermes 镜像安装 |
| `qwenpaw/` | QwenPaw | QwenPaw 目录插件，注册 `staffos` channel | 见其 README |

## 生效方式

bridge 在构建引擎镜像时打进镜像，不由平台在运行时下发。改了 bridge 代码要重建并重新部署对应的引擎镜像，见[引擎镜像构建](../artifacts/README.md)的常见问题一节。

bridge 只转发消息，不改写消息文本。判断引擎能力时读引擎源码，不要从 bridge 的透传代码反推。
