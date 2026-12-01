# 后端架构设计

## 技术栈

- Python 3.12 + FastAPI + SQLAlchemy（async） + PostgreSQL（火山云 RDS）
- 包管理：uv
- 部署：K8s（火山云 VKE）

### 数据库连接池

SQLAlchemy AsyncAdaptedQueuePool 配置（环境变量可覆盖）：

| 环境变量 | 默认值 | 说明 |
|----------|--------|------|
| `DB_POOL_SIZE` | 10 | 常驻连接数 |
| `DB_POOL_MAX_OVERFLOW` | 20 | 溢出连接数（突发高峰时临时创建） |

总可用连接 = `DB_POOL_SIZE` + `DB_POOL_MAX_OVERFLOW`（默认 30）。SSE 流式端点使用独立的短生命周期 session，不占用连接池配额。

## 核心数据模型

### workspace_tasks（工作区任务）

| 列名 | 类型 | 说明 |
|------|------|------|
| id | VARCHAR(36) PK | UUID |
| workspace_id | VARCHAR(36) FK | 所属工作区 |
| title | VARCHAR(256) | 任务标题 |
| description | TEXT | 任务描述 |
| status | VARCHAR(20) | pending / in_progress / done / blocked / archived |
| priority | VARCHAR(16) | low / medium / high / urgent |
| assignee_instance_id | VARCHAR(36) FK | 负责 Agent 实例 |
| created_by_instance_id | VARCHAR(36) FK | 创建者 Agent 实例 |
| estimated_value | DOUBLE PRECISION | 预估价值（元） |
| actual_value | DOUBLE PRECISION | 实际价值（元） |
| token_cost | INTEGER | 消耗 token 数 |
| blocker_reason | TEXT | 阻塞原因 |
| completed_at | TIMESTAMPTZ | 完成时间 |
| archived_at | TIMESTAMPTZ | 归档时间 |
| created_at | TIMESTAMPTZ | 创建时间 |
| updated_at | TIMESTAMPTZ | 更新时间 |
| deleted_at | TIMESTAMPTZ | 软删除时间 |

**状态流转**：
- pending -> in_progress（Agent 接取）
- in_progress -> done / blocked
- blocked -> pending / in_progress
- done -> archived（人类管理者手动归档）
- 任何状态 -> archived

### workspace_objectives（工作区目标）

| 列名 | 类型 | 说明 |
|------|------|------|
| id | VARCHAR(36) PK | UUID |
| workspace_id | VARCHAR(36) FK | 所属工作区 |
| title | VARCHAR(256) | 目标标题 |
| description | TEXT | 目标描述 |
| progress | DOUBLE PRECISION | 进度 0.0 ~ 1.0 |
| obj_type | VARCHAR(20) | objective（O） / key_result（KR） |
| parent_id | VARCHAR(36) FK | 父级 Objective ID（KR -> O 关联） |
| created_by | VARCHAR(36) FK | 创建者用户 |
| created_at | TIMESTAMPTZ | 创建时间 |
| updated_at | TIMESTAMPTZ | 更新时间 |
| deleted_at | TIMESTAMPTZ | 软删除时间 |

**层级关系**：
- `obj_type=objective`：顶层目标（O），无 parent_id
- `obj_type=key_result`：关键结果（KR），parent_id 指向所属 O

### API 路由

| 方法 | 路径 | 认证方式 | 说明 |
|------|------|---------|------|
| GET | /workspaces/{ws}/blackboard | JWT / proxy_token | 获取黑板（含 tasks + objectives） |
| GET | /workspaces/{ws}/blackboard/tasks | JWT / proxy_token | 任务列表（支持 ?status= 筛选） |
| POST | /workspaces/{ws}/blackboard/tasks | JWT / proxy_token | 创建任务 |
| PUT | /workspaces/{ws}/blackboard/tasks/{id} | JWT / proxy_token | 更新任务 |
| POST | /workspaces/{ws}/blackboard/tasks/{id}/archive | JWT / proxy_token | 归档任务 |
| GET | /workspaces/{ws}/blackboard/objectives | JWT / proxy_token | 目标列表 |
| POST | /workspaces/{ws}/blackboard/objectives | JWT / proxy_token | 创建目标 |
| PUT | /workspaces/{ws}/blackboard/objectives/{id} | JWT / proxy_token | 更新目标 |
| GET | /workspaces/{ws}/members | JWT / proxy_token | 工作区成员列表 |
| GET | /workspaces/{ws}/performance | JWT / proxy_token | 团队/个人效能数据 |
| POST | /workspaces/{ws}/performance/collect | JWT / proxy_token | 聚合 per-agent 效能统计 |
| POST | /workspaces/{ws}/performance/attribute-tokens | JWT only | LLM token 归因到任务 |
| GET | /workspaces/trust-policies/check | JWT / proxy_token | 信任策略检查 |
| POST | /workspaces/approval-requests | JWT / proxy_token | 提交审批请求 |
| GET | /workspaces/{ws}/decision-records | JWT / proxy_token | 决策记录列表 |
| GET | /orgs/{org_id}/akr-summary | JWT only | 组织级 AKR 汇总视图（需组织管理员） |

### 认证依赖说明

后端提供两套认证依赖，根据端点是否需要 AI 员工访问来选择：

| 依赖函数 | 认证方式 | 适用场景 |
|---------|---------|---------|
| `get_current_user` | JWT only | 仅人类用户可访问的端点（组织管理等） |
| `get_current_user_or_agent` | JWT + proxy_token fallback | 人类和 AI 员工均可访问（黑板、成员列表、效能等） |
| `get_current_org` | JWT only + org 解析 | 需要组织上下文的人类专用端点 |
| `get_current_org_or_agent` | JWT / proxy_token + org 解析 | 需要组织上下文且 AI 员工可访问（信任策略等） |

`proxy_token` 认证流程：Bearer token 匹配 `instances.proxy_token` -> 找到实例创建者 -> 返回创建者的 User 对象。AI 员工以创建者身份调用 API，继承其组织和工作区权限。

### 持续工作循环机制

- **定时保底**：`WorkspaceSchedule` cron 定时器，每 4 小时发送"任务巡检"系统消息给 Agent
- **事件即时**：任务状态变更时 SSE 广播 `task:status_changed`，后端同时发送系统消息提醒 Agent
- **人类手动**：管理者在黑板创建/分配任务

### Docker Compute Provider 数据目录

Docker 实例数据统一存放在 `DOCKER_DATA_DIR` 指向的目录（默认 `~/.staffos/docker-instances`），由 `docker_constants.py` 定义。

Docker Compose 部署时，宿主机目录在 macOS/Linux 默认使用 `$HOME/.staffos/docker-instances`；Windows 则必须通过 `STAFFOS_DATA_DIR` 显式指定，否则 Compose 直接报错。后端容器内的 `DOCKER_DATA_DIR` 固定为 `/staffos-data`，用于本地读写 compose 文件和实例数据；`DOCKER_HOST_DATA_DIR` 保存宿主机原始路径，专门用于生成交给宿主机 Docker daemon 执行的 bind mount 源路径。

| 变量 | 作用域 | 说明 |
|---|---|---|
| `DOCKER_DATA_DIR` | 后端进程 | 容器内工作目录；宿主机直跑时仍可直接指向实际数据目录 |
| `DOCKER_HOST_DATA_DIR` | 后端进程 | 宿主机原始路径，供生成子 compose bind source 使用 |
| `STAFFOS_DATA_DIR` | docker-compose.yml | 宿主机数据目录；Windows 必填，Mac/Linux 可选 |

### 实例访问令牌查看与重设

#### Portal（用户门户）接口

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /instances/{instance_id} | 返回实例详情，`env_vars.OPENCLAW_GATEWAY_TOKEN` 用于前端展示脱敏后的访问令牌 |
| POST | /instances/{instance_id}/sync-token | 从运行中 Pod 日志同步当前令牌，仅用于补齐缺失令牌 |
| POST | /instances/{instance_id}/regenerate-token | 生成新的访问令牌，写回配置并触发实例重启 |

#### 数据一致性要求

- **数据库字段**：
  - `instances.proxy_token`：作为 OpenClaw gateway（网关）认证令牌来源
  - `instances.env_vars.OPENCLAW_GATEWAY_TOKEN`：实例环境变量中的访问令牌
  - `instances.env_vars.STAFFOS_TOKEN`：与 `OPENCLAW_GATEWAY_TOKEN` 保持一致，供实例侧 Agent 通信使用
- **运行时配置**：
  - ConfigMap 中的 `OPENCLAW_GATEWAY_TOKEN` 与 `STAFFOS_TOKEN` 必须与数据库保持一致
  - `openclaw.json` 中的 `gateway.auth.token` 由 `instance.proxy_token` 注入

#### 重设链路

1. Portal 调用 `POST /instances/{instance_id}/regenerate-token`
2. 后端生成新令牌（沿用 `secrets.token_hex(24)`）
3. 后端同步更新 `env_vars.OPENCLAW_GATEWAY_TOKEN`、`env_vars.STAFFOS_TOKEN`、`instances.proxy_token`
4. 后端替换实例对应 ConfigMap
5. 后端复用 `restart_instance()` 触发实例重启
6. Portal 轮询实例状态，待 `restarting`（重启中）恢复为 `running`（运行中）后结束提示

#### 失败处理

- ConfigMap 更新或重启触发失败时，后端需回滚数据库中的令牌相关字段
- 如已写入 ConfigMap，则需尽量恢复旧 ConfigMap 内容，避免前端显示新令牌、实例仍运行旧令牌的状态分裂
- `sync-token` 在补齐令牌时，也必须同步回填 `instances.proxy_token`，避免 `gateway.auth.token` 继续读取旧值或空值

### 管理端会话管理 API

管理员可全局查看和管理所有用户的工作台会话，路由文件 `app/api/portal/sessions_admin.py`，挂载在 `api_router` 下前缀 `/workbench`，使用 `require_admin` 依赖做权限控制。

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /workbench/admin/sessions | 全局会话列表（支持 kind/status/user_id/from_time/to_time/q 筛选） |
| GET | /workbench/admin/sessions/stats | 会话统计概览（总数/活跃数/今日新增/按类型分布） |
| GET | /workbench/admin/sessions/{session_id}/messages | 查看任意会话的消息内容（分页） |
| DELETE | /workbench/admin/sessions/{session_id} | 软删除任意会话（管理员操作，无属主检查） |

### 记忆系统

AI 员工的记忆系统让 AI 员工保留跨会话的工作上下文。记忆分为三层：每日记忆（`memory/`）、摘要整合（`digest/`）、兴趣主题（`interests.yaml`）。

#### 记忆分层架构

| 层级 | 存储位置 | 说明 |
|------|---------|------|
| 每日记忆 | agent 工作区 `memory/YYYY-MM-DD/*.md` | 每条记忆为一个 Markdown 文件，含 YAML front matter（title/created_at）+ 正文 |
| 摘要整合 | agent 工作区 `digest/*.md` | 定期对 `memory/` 目录进行 LLM 摘要整合后的结果 |
| 兴趣主题 | agent 工作区 `digest/interests.yaml` | 从记忆中提取的长期兴趣主题列表（仅 QwenPaw 引擎自动生成） |

#### 跨引擎记忆读写服务（MemoryService）

`app/services/memory_service.py` 提供统一的记忆文件读写接口，通过 `RemoteFS`（DockerFS / PodFS）访问 agent 工作区：

| 方法 | 说明 |
|------|------|
| `read_memory_files()` | 扫描 `memory/` 目录，按修改时间倒序返回最近 N 条记忆 |
| `read_digest()` | 读取 `digest/` 目录下的摘要文件和 `interests.yaml`（仅 QwenPaw） |
| `write_memory()` | 向 `memory/YYYY-MM-DD/` 写入一条记忆文件 |
| `build_memory_context()` | 读取记忆并格式化为可注入 system prompt 的文本段落（限制 max_chars） |
| `extract_and_save()` | 从对话中提取关键信息写入 `memory/`（仅 OpenClaw/Hermes，QwenPaw 有自己的 ReMe auto_memory） |

所有文件操作通过 `agent_workspace_rel_for(runtime, agent_key)` 定位工作区，严格按 agent 隔离。

#### 上下文注入机制

`build_context_prompt()` 新增 `memory_context` 参数，在「近期对话」之前插入「长期记忆」段落。三个调用方统一注入：

1. `workspaces.py` 的 `_stream_agent_response()` — 用户主动对话
2. `tunnel/adapter.py` 的 `_do_deliver()` — 隧道消息投递
3. `instance_schedule_service.py` 的 `run_schedule()` — 定时任务对话

记忆读取失败时降级处理（log warning，不阻塞主流程）。

#### 主动记忆调度器（ProactiveScheduler）

`app/services/proactive_scheduler.py` 是平台级主动对话调度器，60 秒轮询检查所有 `running` 且 `proactive_enabled=True` 的实例的触发条件：

| 触发模式 | 条件 | 说明 |
|---------|------|------|
| 空闲触发 | 超过阈值时间（默认 4 小时）无对话 | 基于最近记忆生成跟进消息 |
| 业务触发 | 分配给该 agent 的 `workspace_task` 即将到期（提前 1 小时） | 提醒任务截止 |
| 记忆驱动 | QwenPaw 的 `interests.yaml` 中有活跃兴趣主题，且超过 7 天未被讨论 | 仅 QwenPaw |

主动消息以 `[PROACTIVE]` 前缀标记，复用 `instance_schedule_service.run_schedule()` 的核心链路发送。前端据此区分展示。

`proactive_enabled` 字段控制是否参与主动跟进调度，默认关闭。所有实例（包括通用助手）均默认不开启主动跟进，需用户在详情-记忆 Tab 中手动开启。ProactiveScheduler 当前已在 `main.py` 中暂停启动，避免空闲触发产生大量无效消息。

#### 记忆管理 API

路由文件 `app/api/portal/memory.py`：

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /instances/{id}/memory | 列出 agent 的记忆文件 |
| GET | /instances/{id}/memory/{path} | 读取指定记忆文件内容 |
| PUT | /instances/{id}/memory/{path} | 编辑记忆文件 |
| POST | /instances/{id}/memory/consolidate | 手动触发记忆整合 |
| GET | /instances/{id}/memory/status | 记忆系统状态（条目数、最后整合时间、兴趣主题、主动跟进开关） |
| PATCH | /instances/{id}/proactive/enabled | 开关主动跟进 |
| POST | /instances/{id}/proactive/trigger | 手动触发一次主动对话 |

### SOP（标准操作流程）

SOP 让 AI 员工按定义好的流程处理任务。用户在后端定义图结构流程（节点 + 边），编译器将图结构编译为 `SKILL.md` 文本指令，通过现有 Skill 下发管线安装到实例。不修改闭源引擎，不引入 Python 执行引擎。

#### 数据模型

三张表存储 SOP 的图结构：

| 表名 | 说明 |
|------|------|
| `sops` | SOP 主表 — 流程元信息（name, slug, status, trigger_intents, goal, required_info, start_node_id, terminal_node_ids, compiled_skill_id） |
| `sop_nodes` | SOP 节点 — 流程中的步骤（node_id, type, name, instruction, expected_user_info, allowed_actions, condition） |
| `sop_edges` | SOP 边 — 节点间的跳转规则（source_node_id, next_node_id, condition, priority, label） |

三张表均继承 `BaseModel`（UUID PK + timestamps + soft delete）。`sops` 表的 `(slug, org_id)` 组合使用 Partial Unique Index 保证唯一性。

#### SOP 编译器

`app/services/sop_compiler.py` 负责将图结构编译为 `SKILL.md`：

1. **节点排序**：从 `start_node_id` 出发沿 edges 做 DFS，得到节点线性执行顺序
2. **条件边分组**：同一源节点的多条边按 priority 排序，condition 非空的边标注为条件跳转
3. **编译为 Markdown**：生成 YAML front matter + 触发条件 + 流程步骤 + 条件跳转规则 + 终止条件

#### SOP 与 Skill 的关系

SOP 发布时编译器自动生成/更新一条 `Skill` 记录（slug 为 `sop-{sop.slug}`，source 为 `sop`），manifest 中包含编译后的 `SKILL.md` 文件内容。安装到实例走 `skill_service.install_skill_prerestart()` 管线，卸载走 `skill_service.uninstall_skill()` 管线。

#### SOP API

路由文件 `app/api/sop.py`，挂载在 `api_router` 下前缀 `/sops`：

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | /sops | 创建 SOP |
| GET | /sops | 列出 SOP（分页） |
| GET | /sops/{sop_id} | 获取 SOP 详情（含 nodes + edges） |
| PUT | /sops/{sop_id} | 更新 SOP |
| DELETE | /sops/{sop_id} | 软删除 SOP |
| POST | /sops/{sop_id}/publish | 发布 SOP（触发编译） |
| POST | /sops/{sop_id}/install | 安装 SOP 到实例 |
| GET | /sops/{sop_id}/preview | 预览编译产物 SKILL.md |
| GET | /instances/{instance_id}/sops | 查询实例已安装的 SOP 列表 |

卸载 SOP 复用现有 `POST /instances/{instance_id}/skills/uninstall` 端点（传 `skill_id` 即 SOP 的 `compiled_skill_id`），无需新增独立路由。
