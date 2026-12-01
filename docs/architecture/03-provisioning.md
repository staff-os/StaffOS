# 03 实例与算力：创建员工不总是创建容器

[系列首页](README.md) · 上篇：[API 与控制面](02-control-plane.md) · 下篇：[会话与隧道](04-execution.md)

创建“报告分析员”时，平台需要保存它的名称、配置和访问关系，还要让真正的引擎程序准备好。平台里登记的这名员工叫**实例**。它可能独占一个容器，也可能和其他员工共用一个已有宿主。

容器可以理解为程序的运行环境；K8s 负责在集群中安排这些运行资源，Pod 是其中承载容器的单位。“报告分析员”这个业务身份，与它此刻运行在哪个容器或 Pod，是分开记录的。

## 先把几个对象分清

假设我们选择某种引擎，给分析员设置 CPU、内存和工作目录，再放到一个目标环境运行：引擎回答“用什么程序工作”，规格回答“给多少资源”，算力目标回答“在哪里运行”。下面的表把这些问题对应到代码。

| 概念 | 代码中的含义 | 不要混同 |
|---|---|---|
| Runtime / EngineVersion | [RuntimeRegistry](../../services/backend/app/services/runtime/registries/runtime_registry.py) 定义引擎的配置路径、端口、探针及适配能力；[EngineVersion](../../services/backend/app/models/engine_version.py) 记录可管理的版本 | 引擎类型不是算力类型，注册项也不是本机已拉取的镜像 |
| Cluster / ComputeProvider | 集群是资源目标；[ComputeRegistry](../../services/backend/app/services/runtime/registries/compute_registry.py) 注册 `docker`、`k8s`、`process`，声明各自能否支持 sidecar 等能力 | 平台以 Compose 启动，不代表只能管理 Docker 目标 |
| Environment | [Environment](../../services/backend/app/models/environment.py) 是可复用的部署规格；实例保存本次解析后的生效值 | 编辑环境不是滚动更新存量实例；配置哈希可用来识别差异 |
| Instance / Carrier | [Instance](../../services/backend/app/models/instance.py) 是逻辑员工；[instance_carrier](../../services/backend/app/services/instance_carrier.py) 解析实际承载资源的宿主 | 客居实例有自己的实例 ID、`agent_key`、工作目录，但没有自己的容器 |
| DeployRecord | [部署记录](../../services/backend/app/models/deploy_record.py) 标识某次部署，存结果或错误 | 一个实例的身份不等于某次部署操作的 ID |

## 从“确定创建”到可用

![员工部署先判断共享宿主，再选择 K8s 或其他算力的分支流程](diagram/provisioning@2x.png)

按箭头从上往下看。平台先登记操作，再在后台选择分支；一旦已有目标宿主，就进入客居路径，不再为该员工创建独占容器。[查看 SVG 原图](diagram/provisioning.svg)。

1. [Portal 部署入口](../../services/backend/app/api/portal/deploy.py) 分开提供 `POST /api/v1/deploy/precheck` 和 `POST /api/v1/deploy`。正式请求调用 `deploy_instance`：先把环境套到请求，再解析显式或自动选择的宿主；独占分支解析集群和规格，创建实例及部署记录。
2. 路由注册一个 `asyncio` 任务执行 `execute_deploy_pipeline`，立即向浏览器交回 `deploy_id` 和 `instance_id`。因此 HTTP 成功只表示**请求已受理**。`GET /api/v1/deploy/progress/{deploy_id}` 从 `deploy_progress` 事件中过滤当前部署，输出 SSE，成功或失败时结束；它不是通用历史回放接口。
3. 后台的三条分支都在 [deploy_service.py](../../services/backend/app/services/deploy_service.py)，先判 `host_instance_id`，再判 `compute_provider`。诊断时要照这个优先级，不能按平台启动方式猜。

| 分支 | 实际动作 | 特别需要验证 |
|---|---|---|
| 客居 `_execute_via_attach` | 通过 [QwenPaw Agent API 适配](../../services/backend/app/services/runtime/qwenpaw_agent_api.py) 查找或创建宿主内的 agent，写本实例的隧道身份，安装技能、应用模板，最后启用。重试时可复用已有 agent；部分创建或启用失败走新建 agent 回滚 | 平台不应为这个动作重启整个宿主。技能安装异常可能只记警告，故需验证所需技能，而不只查部署结果 |
| 非 K8s 独占 `_execute_via_compute_provider` | 将部署参数转为 [InstanceComputeConfig / ComputeHandle](../../services/backend/app/services/runtime/compute/base.py)；[Docker provider](../../services/backend/app/services/runtime/compute/docker_provider.py) 管理实例 Compose 和挂载，[Process provider](../../services/backend/app/services/runtime/compute/process_provider.py) 管理开发测试用子进程 | 从实际调用方验证端口、数据挂载和回连地址。Process 与容器的隔离边界不同 |
| K8s 独占 `_execute_deploy_inner` | 走内置分步管道，由 [资源构造器](../../services/backend/app/services/k8s/resource_builder.py) 和 [K8s 客户端](../../services/backend/app/services/k8s/k8s_client.py) 处理工作负载、服务和策略，再按条件同步引擎配置、技能和模板 | 不要假定 K8s 初次部署也走 Docker 那个通用 `create_instance` 分支；资源创建、就绪探针和隧道上线分开判断 |

## 为什么把宿主和身份拆开

共享宿主可以在一个运行环境里容纳多名员工。每名员工有自己的实例 ID、`agent_key` 和工作目录，承载它们的容器却是同一个。所以，新建一名客居员工主要是在宿主内创建配置和工作区；重启宿主则可能让多名员工一起短暂断线。

默认 Compose 的 `shared-host` 在容器级配置后端回连地址，而实例 ID 和 token 按 agent 写入。可以把前者理解为“平台在哪”，后者理解为“我是哪名员工”。如果全部客居员工都不能对话，可以先检查公共地址和宿主；只有一名员工受影响，则继续查它自己的身份和配置。最终仍要用日志和实际连接结果确认。

环境对象和实例配置分开，也方便多个员工复用一套规格。需要注意：修改环境中的默认内存，不会自动证明已运行员工的内存限制随之变化。实例保存的是部署时解析出的实际值，更新存量资源要走对应操作。

重建、重新挂载、取消并非简单地再点一遍创建。先读同一服务的 `rebuild_instance`、`reattach_instance`、`cancel_deploy`，分清要调整的是实例、某次操作还是承载容器。可对照 [重建管道用例](../../services/backend/tests/test_deploy_rebuild_pipeline.py) 和 [Docker 路径用例](../../services/backend/tests/test_docker_provider_paths.py)。

## “创建成功”应检查到哪一步

拿到 `deploy_id`，表示平台接收了创建请求；部署单显示成功，表示对应部署流程完成；隧道上线，表示员工可以和平台交换消息。要确认分析员已经能工作，还要让它完成一次实际任务，例如处理一份测试资料并生成可下载文件。

这几个证据逐步靠近用户的目标。排查时记录 `instance_id` 和 `deploy_id`，就能分别追踪“这名员工”和“这次创建或重建”，不会把旧部署的结果混进本次操作。
