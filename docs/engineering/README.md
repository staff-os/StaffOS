# 开发与运维规范

[根目录 AGENTS.md](../../AGENTS.md) 是项目规则入口。它列出了各项规则的生效范围，以及修改后端或工作台时需一并阅读的目录规则。代码代理和人工贡献者都可直接阅读这些 Markdown 文件。

| 工作内容 | 阅读入口 |
| --- | --- |
| 规划、自审、写文档、搜索和排查 | [开发流程](development-workflow.md) |
| 分支、提交、代码审查和社区贡献 | [Git 与社区贡献](git-conventions.md) |
| 运行环境、实例基础设施和集群操作 | [运行与部署](operations.md) |
| 测试分层、替身边界和验证范围 | [测试策略](testing.md) |
| 准备发版、部署、转生产和初始化命令 | [发版与部署技能](../../.agents/skills/release-deploy/SKILL.md) |

根目录和服务目录的 `CLAUDE.md`、`GEMINI.md` 导入同目录的 `AGENTS.md`。其他工具如果未自动加载规则或技能，可从根目录 `AGENTS.md` 按任务打开对应文件。
