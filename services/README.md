# services/

平台核心服务目录。

## 目录结构

| 子目录 | 说明 |
|--------|------|
| `backend/` | 后端 API 服务（Python 3.12 + FastAPI + SQLAlchemy） |
| `llm-proxy/` | LLM 代理服务（Python + FastAPI），负责 AI 推理能力中继 |
| `workbench/` | 工作台前端（React + Tailwind CSS），包含认证、管理端、工作台全功能 |

## 使用方法

各服务的启动方式见 `deploy/dev.sh` 或对应子目录的 README。
