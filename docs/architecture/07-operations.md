# 07 数据、部署与诊断：哪些状态能在重启后留下

[系列首页](README.md) · 上篇：[模型网关](06-model-gateway.md)

前几章说明了任务怎么执行，这一章关心“执行后留下什么”。生成报告时，平台会保存员工和任务记录，实际报告存成文件，同时内存里还有正在收发消息的连接与任务。它们的保存位置和恢复方式不同。

“持久化”就是把需要保留的数据写入数据库或文件存储，让它不随某个程序退出而消失。进程内存则用于当前正在进行的工作。判断重启后能恢复什么，先分清数据属于哪一类。

![数据库、文件存储和进程内存分别保存什么，以及后端重启后的变化](diagram/data-lifetime@2x.png)

从左到右分别看记录、文件和正在运行的状态。每列下方说明后端进程重启后的情况；这不代表数据库或磁盘本身发生故障时也能自动恢复。[查看 SVG 原图](diagram/data-lifetime.svg)。

## 数据地图

以报告任务为例：会话记录让你知道用户提出了什么，run 和事件让你知道员工做到了哪一步，文件存储让你真正拿到报告。要恢复完整工作，需要同时保留相关记录与文件，并正确处理已中断的执行。

| 数据类别 | 持久位置和关系 | 重启或清理意味着什么 |
|---|---|---|
| 资源与操作 | [实例](../../services/backend/app/models/instance.py) 关联集群、环境和宿主；[部署记录](../../services/backend/app/models/deploy_record.py) 记录一次操作。实例 slug 的唯一索引只覆盖未删除行 | 资源的软删除与销毁底层算力是不同动作；查历史要说明是否过滤 `deleted_at` |
| 协作与聊天 | [会话](../../services/backend/app/models/workbench_session.py) 关联用户、办公室、讨论和可选实例；一条会话有多条 [AgentRun](../../services/backend/app/models/agent_run.py)，每轮又有多条 [AgentRunEvent](../../services/backend/app/models/agent_run_event.py) | 最终消息供人阅读，运行事件用于还原过程。高频 delta 可批量提交，[保留策略](../../services/backend/app/services/trace_retention.py) 也可清理旧 delta，不是每一帧永远可重放 |
| 资料、附件与产物 | [知识模型](../../services/backend/app/models/knowledge.py) 管原件引用、文档、分块、向量和关联；[storage_service](../../services/backend/app/services/storage_service.py) 在本地文件和 S3 实现之间分派；实例工作目录又是另一类文件 | 只备份数据库不能还原原件或员工工作目录；知识库重建时物理替换的是派生 chunk，不应据此把业务对象设计成硬删除 |
| 投递与重试 | [队列服务](../../services/backend/app/services/runtime/messaging/queue.py) 提供 enqueue/dequeue、ack/nack、重试提升和死信恢复；[pg_notify](../../services/backend/app/services/runtime/pg_notify.py) 提供进程间通知机制 | 队列记录与通知不同；通知基础设施并没有把现存的 WebSocket 或 `asyncio.Task` 变成共享对象 |
| 进程内瞬时状态 | 部署 task、[隧道连接](../../services/backend/app/services/tunnel/adapter.py)、[聊天泵](../../services/backend/app/services/run_stream_hub.py) 驻留后端进程 | 页面重连、员工重连、后端重启是三种故障；增加副本前应单独验证连接归属、后台作业去重及启动收敛，不由共享数据库推定高可用 |

## 默认部署与持久化边界

[Compose 清单](../../docker-compose.yml) 把平台需要启动的服务、端口和挂载放在一起描述。它方便一次管理这些组件；每个组件仍有自己的进程、日志和数据。

端口映射中，左边是宿主机对外提供的端口，右边是容器里的端口。例如默认后端的 `4510→8000`，表示访问宿主机的 4510 会转到后端容器的 8000。默认服务如下：

| 服务 | 默认端口映射 | 负责什么 |
|---|---|---|
| `workbench` | `80→80` | 提供网页，把 API 请求转给后端 |
| `staffos-backend` | `4510→8000` | 处理业务、权限、隧道和后台任务 |
| `llm-proxy` | `4511→8080` | 处理模型调用与用量 |
| `shared-host` | `4519→8088` | 承载共用宿主的员工 |
| `postgres` | `5432→5432` | 保存平台记录和向量数据 |

前四项可由对应环境变量覆盖。后端和代理等待数据库的 `pg_isready` 检查，前端声明依赖后端；实际是否能完成一次员工任务，还要沿调用链验证。

- PostgreSQL 使用带 pgvector 的镜像，默认数据位于 `volumes/postgres`。表结构演进归[后端迁移目录](../../services/backend/alembic/)管理。[后端镜像](../../services/backend/Dockerfile) 默认命令先做迁移再启动 Uvicorn；[应用 lifespan](../../services/backend/app/main.py) 也有受 `SKIP_AUTO_MIGRATE` 控制的迁移分支。实际行为取决于启动命令和环境，不应盲目补跑迁移。
- 后端挂载 Docker socket、实例数据目录和只读的 `/host-config`。`DOCKER_DATA_DIR` 是后端容器能读写的位置，`DOCKER_HOST_DATA_DIR` 是宿主 Docker daemon 解释的路径。即使它们指向相同文件，路径字符串也未必相同。[remote_fs](../../services/backend/app/services/nfs_mount.py) 封装 Pod 或 Docker 文件访问；不要把一个容器里的绝对路径直接交给另一个环境使用。
- `shared-host` 挂载 `builtin-host-1/data`；代理另有 `CODEX_HOME` 挂载。这些卷与数据库分离。[backup_service](../../services/backend/app/services/backup_service.py) 区分 Docker/K8s 实例备份、恢复、克隆；恢复后的密钥同步和克隆身份重置说明复制工作目录不等于复制一个可安全投产的新员工。
- [artifacts](../../artifacts/README.md) 管员工引擎镜像和 [Ingress 制品](../../artifacts/ingress-controller/deploy.yaml)，[deploy](../../deploy/README.md) 管平台构建与部署，[K8s 清单](../../deploy/k8s/) 是另一种平台部署材料。构建镜像、部署平台、给某员工创建资源，是三件不同的事。正式发布、初始化与部署脚本由操作者手动执行。

## 为什么同一个文件会出现不同路径

“挂载”让容器通过一个目录访问外部保存的数据。可以把同一份文件想成有两个地址：宿主机看见一个路径，后端容器里看见另一个路径。后端需要把文件读写到它看得见的位置；创建新员工容器时，Docker daemon 又需要一个它能理解的宿主机路径。

所以源码区分 `DOCKER_DATA_DIR` 和 `DOCKER_HOST_DATA_DIR`。排查“配置写了却没生效”，除了检查内容，还要核对是不是写进了真正被员工挂载的目录。客居员工还要确认路径中使用的是自己的 `agent_key`，避免把宿主位置和员工工作区混为一谈。

## 按用户看到的现象逐层检查

| 现象 | 先查 | 再查 | 不足以证明恢复的信号 |
|---|---|---|---|
| 工作台打不开或登录循环 | 浏览器加载的静态资源、反代和初始化状态 | 后端 `/api/v1/health`、身份刷新、项目范围和改密分支 | Nginx 返回首页 |
| 已创建员工但不能对话 | 用 `deploy_id` 查部署结果，再用 `instance_id` 区分宿主/客居/独占 | [实例探活](../../services/backend/app/services/instance_health_checker.py)、回连地址、隧道认证和单轮 run | 数据库有一条 Instance，或宿主容器 running |
| 有聊天输入但无输出 | 用户消息是否已提交、实例隧道是否在线 | run 事件、工具审批、代理调用、上游返回，再看 SSE 反代 | 消息已显示在左侧预览 |
| 模型调用有记录但找不到交付物 | 区分模型调用、工具执行和产物登记 | [会话产物](../../services/backend/app/services/session_artifacts.py)、员工真实目录、可下载性 | 用量非零，或模型文本自述“已生成文件” |
| 看得到终端入口但连不上 | WebSocket Upgrade 和实例算力类型 | [终端适配器](../../services/backend/app/services/terminal/adapter.py) 当前有 Docker 实现；K8s 的 `supports` 返回 `False` | K8s 提供了其他 exec 操作 |

**建议的运行验收（本次未执行）：** 在获准的测试环境，按 Compose 服务分别看状态和日志；创建测试员工，记下实例/部署 ID；确认隧道后要求它完成一项无副作用的小任务并交付文件；检查 run 终态、下载文件核对内容，再查看对应模型用量。仅当实际目标是 K8s 时才按明确的 context 查集群。这个顺序能把“页面正常”和“员工真的能做事”分开。

## 用一个具体故障练习读代码

假设分析员已经说“报告生成好了”，但页面没有下载入口。先定位该轮 `run_id`，检查是否有工具执行结果和产物事件；再查 [会话产物处理](../../services/backend/app/services/session_artifacts.py) 与实际工作目录，确认文件存在且可以访问；最后才检查前端有没有把已收到的产物展示出来。

这样每一步都能缩小问题范围：可能文件没有真正生成，也可能生成后没有登记，或已登记但展示失败。数据库、实例目录和前端各提供不同证据，按顺序核对比只重启服务更容易找到原因。
