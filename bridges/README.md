# bridges/

桥接服务目录，负责将外部 AI 引擎接入平台。

## 目录结构

| 子目录 | 说明 |
|--------|------|
| `hermes/` | Hermes 桥接服务 |
| `qwenpaw/` | QwenPaw 桥接服务 |

## 说明

桥接服务作为独立 Python 包安装，CLI 命令名（如 `hermes-staffos-bridge`）由 `pyproject.toml` 的 entry point 定义，与目录名独立。
