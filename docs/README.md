# 文档索引

按你要做的事选择入口。第一次接手代码，先读[架构与代码导读](architecture/README.md)。

## 部署与使用

| 文档 | 内容 |
|------|------|
| [根 README](../README.md) | 用 Docker Compose 启动整套服务，部署前的安全与备份提示 |
| [公开源码版部署说明](guides/public-setup.md) | 公开版不附带的镜像与数据，引擎镜像和 DataAgent 的配置要求 |
| [计算后端部署指南](guides/compute-provider.md) | 配置 Docker 或 K8s 集群作为实例运行环境，环境变量与排障 |
| [引擎镜像构建](../artifacts/README.md) | 构建 OpenClaw、Hermes、QwenPaw、DataAgent 引擎镜像 |
| [发版与部署脚本](../deploy/README.md) | 平台组件的发版、部署与首次初始化 |

## 架构与代码导读

[architecture/](architecture/README.md) 按一次请求的经过分七章，每章给出源码入口：

| 章节 | 回答的问题 |
|------|-----------|
| [01 接入与工作台](architecture/01-workbench.md) | 应用从哪里启动，登录、切会话和错误提示由谁处理 |
| [02 API 与控制面](architecture/02-control-plane.md) | Portal、Admin 和外部 API 的区别，权限在哪一层判断 |
| [03 实例与算力](architecture/03-provisioning.md) | 环境、引擎、宿主、实例的区别，部署成功代表什么 |
| [04 会话、隧道与插件](architecture/04-execution.md) | 消息怎样往返，断线后什么能恢复 |
| [05 协作与能力模块](architecture/05-domains.md) | 项目、分诊、知识、技能、记忆和工具如何配合 |
| [06 模型网关](architecture/06-model-gateway.md) | 系统 Key 与个人 Key 如何选择，用量如何归属 |
| [07 数据、部署与诊断](architecture/07-operations.md) | 什么存库、存文件、只在内存，怎样分层验收 |

## 功能设计

记录已落地功能的设计取舍、接口与数据约定。改动相关功能时同步更新。

| 文档 | 内容 |
|------|------|
| [后端模块设计](design/backend-modules.md) | 工作区黑板、Agent 鉴权、实例访问令牌、管理端会话、记忆系统、SOP |
| [外部 API 设计](design/external-api.md) | 用 API Key 从外部调用智能体：端点、SSE 事件、幂等键、审批 |
| [工作台工具审批交互](design/tool-approval.md) | 工具审批卡片、提问卡片与答案回到引擎的数据流 |
| [工具权限策略](design/tool-permission-policy.md) | 模板声明的工具权限、有效权限视图与执行点 |
| [工作台设计系统](design/frontend-design-system.md) | AgentOS 界面的 token、组件契约与过程可视化模式 |

## 工程规范

规则入口是根目录 [AGENTS.md](../AGENTS.md)，修改后端或工作台时同时阅读 [services/backend/AGENTS.md](../services/backend/AGENTS.md) 或 [services/workbench/AGENTS.md](../services/workbench/AGENTS.md)。

| 文档 | 内容 |
|------|------|
| [贡献指南](../CONTRIBUTING.md) | 本地开发环境、提交前检查、提交信息格式 |
| [开发流程](engineering/development-workflow.md) | 计划与自审、设计文档同步、排查与验证 |
| [Git 与社区贡献](engineering/git-conventions.md) | 分支、提交、社区 PR 的审阅与合并 |
| [运行与部署规范](engineering/operations.md) | 运行排查、K8s 操作、代理与网络、引擎与计算后端 |
| [测试策略](engineering/testing.md) | 测试分层、测试库、测试替身边界、CI 中的测试 |
| [代码审查标准](../.github/instructions/code-review.instructions.md) | 审查维度与分级判定 |

## 组件说明

各目录 README 说明本目录的用途、结构与用法：[后端](../services/backend/README.md)、[工作台](../services/workbench/README.md)、[LLM Proxy](../services/llm-proxy/README.md)、[通道插件](../plugins/README.md)、[引擎桥接](../bridges/README.md)。

## 其他

- [上游版权与第三方许可](upstream-notices.md)
