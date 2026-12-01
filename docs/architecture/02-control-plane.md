# 02 API 与控制面：谁可以操作哪个对象

[系列首页](README.md) · 上篇：[接入与工作台](01-workbench.md) · 下篇：[实例与算力](03-provisioning.md)

用户点击“创建员工”或“查看会话”，浏览器会把请求交给后端的 API。API 可以理解为系统对外提供的办事入口。后端要理解参数、确认请求者身份、检查他能否操作目标对象，再调用业务代码处理。

这一部分常称为“控制面”，因为它负责登记资源、检查权限和安排操作。StaffOS 用 FastAPI 组织这些入口，把具体工作放在不同的业务服务中。

![一条请求在后端的职责分工，以及认证和授权的区别](diagram/control-plane@2x.png)

从左往右看每个环节回答的问题。下方特别区分了认证与授权：确认“你是用户 A”之后，还要确认“A 能不能修改这个员工”。[查看 SVG 原图](diagram/control-plane.svg)。

## 先找到请求走的是哪个入口

读代码时，从 [main.py](../../services/backend/app/main.py) 看统一路径前缀，在 [api/router.py](../../services/backend/app/api/router.py) 看子路由和权限依赖，再进入端点函数与业务服务。例如一个函数只写了 `/chat-messages`，挂载到外部 API 后，完整路径才是 `/api/v1/external/chat-messages`。

| 入口 | 调用方与身份 | 实际职责 |
|---|---|---|
| `/api/v1/auth`、系统初始化 | 登录前后的浏览器 | [auth](../../services/backend/app/api/auth.py) 提供账号/密码、验证码、刷新和当前用户等入口；[system_init](../../services/backend/app/api/system_init.py) 处理首次初始化。外部身份源是否配置有效须另验，不能由项目简介推定 |
| `/api/v1/instances`、`/workbench`、`/projects` 等（均在 `/api/v1` 下） | 已登录用户为主 | [Portal 端点](../../services/backend/app/api/portal/) 处理实例成员、文件、会话、终端和项目上下文；共享资源还需检查成员或资源归属 |
| `/api/v1/admin` | 管理视图 | 并非统一“超管才能用”：有复用公共子路由的，有读路由要求登录的，也有写路由挂 `require_admin` 的。具体操作看挂载依赖及端点内部检查 |
| `/api/v1/external` | 使用实例 API Key 的外部业务系统 | [external.py](../../services/backend/app/api/external.py) 提供阻塞或流式聊天、停止、审批与历史；把外部会话记为 `kind=external`，携带幂等键的请求走预留与指纹检查 |
| `/api/v1/tunnel/connect` | 员工桥接程序 | [tunnel.py](../../services/backend/app/api/tunnel.py) 接 WebSocket 后交给隧道适配器认证实例。这不是浏览器 JWT 登录，也不是上游模型的凭证 |

## 一次资源请求的分工

以项目中的员工为例。浏览器传 `X-Project-Id`，是在告诉后端“我现在查看这个项目”。使用 [get_project_scope](../../services/backend/app/core/deps.py) 的端点会验证该项目是否对当前用户开放，再让后续查询按这个范围筛选。`scope` 就是这次请求的资源范围。

没有这个请求头时，该依赖不做项目筛选，后续身份和资源检查仍然需要执行。通过路径访问项目的 `get_current_project` 是另一套依赖，不可访问时可以返回 404。因此，给新接口加项目隔离时，要确认它真的使用了相应依赖和查询条件。

再看一条写请求：schema 规定哪些字段可以传；service 完成业务操作；DB session 是这段代码与数据库打交道的上下文，与用户的聊天会话无关。[db.py](../../services/backend/app/core/db.py) 的 `get_db` 会提供并关闭它，但具体代码仍要决定何时提交变更（`commit`）或撤销当前事务（`rollback`）。

例如 [部署端点](../../services/backend/app/api/portal/deploy.py) 遇到唯一约束冲突，会先 rollback，再返回“标识已存在”这类业务错误。耗时的部署另起后台任务，浏览器先拿到操作编号。

[异常处理](../../services/backend/app/core/exceptions.py) 和 [公共响应格式](../../services/backend/app/schemas/common.py) 约定了普通错误的字段。`error_code` 便于程序区分错误，`message_key` 便于前端翻译，`message` 提供可读说明。SSE 流、下载文件和独立模型代理各有自己的返回格式，调用方需要按接口类型处理。

## 不同请求者需要不同凭据

人通过 [security.py](../../services/backend/app/core/security.py) 建立登录身份；允许员工调用的平台接口可依赖 `get_current_user_or_agent`，仍须按实例收窄资源。外部应用通过 [api_key_auth.py](../../services/backend/app/core/api_key_auth.py) 绑定到实例，而 [LLM Proxy](06-model-gateway.md) 识别的是模型调用主体。它们都可能表现为请求头中的 token，但不能据此互换。涉及账号、项目、平台管理员、实例成员的写操作，应同时覆盖“本人能做”和“其他已登录用户不能做”。

## 应用启动本身也是控制流程

`lifespan` 是应用启动和退出时执行的流程。启动时，后端会迁移表结构、准备初始数据、处理上次中断的运行、核对部署状态，并启动调度与知识入库恢复等工作。“收敛遗留 run”就是把已经中断却还显示运行中的记录整理为明确结果。

迁移失败会阻止正常启动；部分同步工作则在后台继续。判断初始化是否完成，需要查看相应任务的结果。操作审计通过 [hooks](../../services/backend/app/core/hooks.py) 发出，再由 [audit_handler](../../services/backend/app/services/audit_handler.py) 接收。比如管理员修改员工配置，应查“谁改了什么”的审计；员工生成报告失败，应查那轮执行事件。

## 控制面模块速查：同名概念先分家

| 要改的行为 | 第一站 | 代码划分的理由 |
|---|---|---|
| 机构树、成员与资源可见性 | [organization_service](../../services/backend/app/services/organization_service.py) 的 `resolve_scope_paths`、`build_tree`；实例另看 [instance_member_service](../../services/backend/app/services/instance_member_service.py) 的 `check_instance_access` | 机构子树、项目成员、实例成员是不同范围；给用户调整机构不等于给某个实例授予操作权 |
| 镜像、规格、环境与系统设置 | [registry_service](../../services/backend/app/services/registry_service.py) 解析镜像仓库并获取 tag；[spec_preset_service](../../services/backend/app/services/spec_preset_service.py) 管规格预设，[config_service](../../services/backend/app/services/config_service.py) 管系统配置 | 镜像仓库回答“能拉哪个版本”，技能市场回答“可安装什么能力”，不要因为都有 `registry` 就改错服务 |
| 运行时能力目录 | [runtime_platform](../../services/backend/app/api/runtime_platform.py) 枚举 runtime、compute、transport、channel、context bridge、hook 和消息中间件顺序 | 这些是运行中注册的适配描述，不是每个实例的在线状态。增加注册项、接通执行路径、提供实际镜像是三项独立证据 |
| 组件可观测性 | [observability](../../services/backend/app/api/observability.py) 追踪工作区消息、队列、熔断和死信；[agent_trace](../../services/backend/app/api/portal/agent_trace.py) 关注一次任务的执行轨迹 | 查“群消息没送到”从投递记录开始；查“员工做到了哪一步”从 run 开始；查“谁修改了配置”用审计 |
