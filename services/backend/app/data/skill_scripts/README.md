# StaffOS AI 工具脚本

AI 员工可直接通过 bash 调用的 Python CLI 工具脚本。纯标准库实现，无第三方依赖。

## 目录结构

```
skill_scripts/
  _api_client.py             # 公共 HTTP 客户端（认证、错误处理）
  staffos_blackboard.py     # 黑板操作（内容、任务、目标、帖子）
  staffos_shared_files.py   # 共享文件管理
  staffos_performance.py    # 效能统计
  staffos_proposals.py      # 审批提案
  staffos_skill_discovery.py # 技能市场
  README.md
```

## 环境变量

所有脚本通过以下环境变量认证，由框架在启动 agent 时注入：

| 变量 | 说明 |
|------|------|
| `STAFFOS_API_URL` | Backend API 地址（如 `http://localhost:4510/api/v1`） |
| `STAFFOS_TOKEN` | 实例 proxy_token |
| `STAFFOS_WORKSPACE_ID` | 当前工作区 ID |
| `STAFFOS_INSTANCE_ID` | 当前实例 ID（可选，部分脚本的默认值） |

## 使用方式

```bash
python3 ~/.staffos/tools/staffos_blackboard.py list_tasks --status pending
python3 ~/.staffos/tools/staffos_blackboard.py create_task --title "审查文档" --priority high
python3 ~/.staffos/tools/staffos_shared_files.py list_files --path /
python3 ~/.staffos/tools/staffos_skill_discovery.py search --keyword "blackboard"
```

每个脚本均支持 `--help` 查看完整用法。

## 设计原则

- 纯标准库（`urllib.request` + `json`），无需 `pip install`
- 输出 JSON，方便 agent 解析
- 错误时返回非零退出码 + JSON 错误信息
- 通过 `_api_client.py` 共享认证和 HTTP 请求逻辑

## 部署

安装技能时，SkillInstallAdapter 将脚本部署到实例的 `~/.staffos/tools/` 目录。
`_api_client.py` 作为共享模块一同部署，所有脚本通过相对导入使用。
