# 05 协作与能力模块：从一句需求到交付物

[系列首页](README.md) · 上篇：[会话与隧道](04-execution.md) · 下篇：[模型网关](06-model-gateway.md)

这一层把平台的基本能力组织成一项完整工作。以“分析资料并生成报告”为例，平台先确定任务由谁处理；员工执行时可能需要知识库、技能和工具；完成后还要留下报告文件、执行记录和验收结果。

可以按三个问题读本章：**谁来做、靠什么做、做完留下什么。** 项目和办公室帮助组织人、员工与资料；调度负责选择处理方式；知识、技能和工具提供执行所需能力。

## 项目、办公室与调度

“项目”表达一项工作及其资源范围；“办公室”是成员和员工协作的空间；“会话”记录其中的一段交流。例如做一份行业报告，可以把相关成员、资料和交付放在项目范围内，再通过协作空间让员工交流。具体资源是否可见，仍由相应权限检查决定。

| 模块 | 对象与实现 | 关键区别 |
|---|---|---|
| 项目 | [project_service](../../services/backend/app/services/project_service.py) 与 [项目 API](../../services/backend/app/api/portal/projects.py) 管项目和成员；[ProjectScope](../../services/backend/app/services/project_scope.py) 供资源查询收窄范围 | 项目是资源与访问上下文，不是一条聊天记录 |
| 办公室与群聊 | [workspace_service](../../services/backend/app/services/workspace_service.py) 管协作空间，[conversation_service](../../services/backend/app/services/conversation_service.py) 管讨论，[workspace_message_service](../../services/backend/app/services/workspace_message_service.py) 写消息 | `WorkspaceMember` 对应人类成员，`WorkspaceAgent` 关联员工；同一空间可以有多条讨论 |
| 黑板、任务与交付 | [黑板 API](../../services/backend/app/api/blackboard.py) 处理帖子、回复和任务等协作内容；[task_acceptance](../../services/backend/app/services/task_acceptance.py) 处理验收；[project_deliverable](../../services/backend/app/models/project_deliverable.py) 是项目交付物模型 | 聊天流里说“已完成”和业务对象被验收是不同的证据 |
| 模板 | [实例模板服务](../../services/backend/app/services/instance_template_service.py) 描述单员工配置；[工作区模板部署](../../services/backend/app/services/workspace_template_deploy_service.py) 按选择筛选模板成员，部署多个实例并等待结果 | 模板不等于运行实例；工作区部署和下属实例部署有各自的进度 |

## 谁接下这项任务

![任务经过候选召回和计划判断后进入澄清、自办或委派路径](diagram/collaboration@2x.png)

上半部分是收到需求后的准备，下面三列是可能的处理结果。这张图对应统一任务入口的分流，已经绑定员工的普通单聊可以直接走执行链路。[查看 SVG 原图](diagram/collaboration.svg)。

[matcher](../../services/backend/app/services/triage/matcher.py) 的“召回”就是从可选员工中找出候选人；[planner](../../services/backend/app/services/triage/planner.py) 生成处理计划；[orchestrator](../../services/backend/app/services/dispatch/orchestrator.py) 按计划组织下一步。它的 `route_of` 先检查是否需要澄清且有具体问题，再检查是否自办，最后看是否选出了员工。没有选定员工时，回落到通用助手；若助手也不可用，后续另有失败或回退处理。

例如用户只说“帮我做个分析”，系统可能需要追问范围；要求通用助手解释一段资料，可以由它自己处理；需要已选定员工协作时，编排器会建立协作空间、邀请员工、派单、汇总和评估结果。

调度过程由 [DispatchRun](../../services/backend/app/models/dispatch_run.py) 记录，员工实际执行另记 `AgentRun`。这好比“安排一项工作”和“某人完成其中一次执行”各有记录。因此，一个需求下面出现多个 run 是可以解释的。

协作消息由 [MessageBus](../../services/backend/app/services/runtime/messaging/bus.py) 统一处理。“消息信封”是带着发送者、工作区和内容的一份结构化数据；“中间件”是依次检查或加工它的步骤。源码按顺序注册校验、过滤、限流、语义处理、选接收方、熔断、传输和审计等步骤，其中某一步可以决定不再继续。

排查群里无人应答，先看是否选中了接收方，再查投递和[队列处理](../../services/backend/app/services/runtime/messaging/queue_consumer.py)。[调度群归档](../../services/backend/app/services/dispatch/group_archive.py) 会把调度产生的闲置群收起来，同时保留消息、成员和任务关系，便于以后回查。

## 知识库：上传成功、入库完成、语义命中是三件事

知识库让员工可以查找资料中的相关片段。长文通常先拆成小段，称为分块（chunk）；向量化（embedding）把文字转成一组数字，用来比较内容的相似程度。关键词查字词是否匹配，向量检索比较表示出的相似程度，混合检索把两种分数结合。结果仍需检查是否真正回答了用户的问题。

![知识库的资料准备和检索流程，以及向量失败时的文本保留](diagram/knowledge@2x.png)

先读上半行“资料准备”，再读下半行“用户检索”。两个过程发生在不同时间：文件上传后先处理，用户提问时再检索准备好的分块。中间的提示解释了为什么 `ready` 还需要结合向量状态理解。[查看 SVG 原图](diagram/knowledge.svg)。

1. [知识库 API](../../services/backend/app/api/knowledge_bases.py) 收文件并检查访问；[document_service](../../services/backend/app/services/knowledge/document_service.py) 管原文件引用、文档记录、重试和重切分。原文件内容由[存储服务](../../services/backend/app/services/storage_service.py)处理，不是把大文件塞进消息表。
2. [ingest_worker](../../services/backend/app/services/knowledge/ingest_worker.py) 用独立 DB 会话读取原件、提取文本、切块、分批向量化并更新阶段。文档的解析配置优先于库默认配置。重跑前清理旧的派生 chunk，避免同一文档重复命中。
3. 向量服务失败并不必然使整篇文档 `failed`：文本块仍可入库，`ready` 的文档也可能带 embedding 错误、部分或全部块无向量。查“上传了却搜不准”，应同时看处理阶段、错误和有向量块数。
4. 本地 `search` 支持关键词（`ILIKE`）、向量、加权混合及可选重排；某些向量不可用情况回落关键词，返回实际检索方式。[外部知识库](../../services/backend/app/services/knowledge/external_retrieval.py) 则向外部检索服务发请求、映射命中，不是本地切块的另一种配置。
5. [知识权限](../../services/backend/app/services/knowledge/permissions.py) 区分用户可见性与员工显式绑定；员工不能仅因其凭证解析到创建者，就继承创建者所有知识库。查私有内容串用时，应先区分用户与员工身份，再看项目、办公室和 KB 关联。

## 员工身上还有哪些能力

这些能力在界面上都可能表现为配置项，但用途不同。知识库提供“可以查什么资料”；技能提供“这类事怎么做”的说明和资源；MCP 让员工接触外部工具；记忆保存这个员工以后还需要用的信息。

| 模块 | 实现入口 | 实现与验证要点 |
|---|---|---|
| 技能与市场 | [skill_service](../../services/backend/app/services/skill_service.py)、[registry_aggregator](../../services/backend/app/services/registry_aggregator.py)、[安装适配接口](../../services/backend/app/services/runtime/skill_install_adapter.py) | 目录发现、平台记录和实际写入员工工作区分开；要验证某工具可用，不能只查市场列表 |
| SOP | [sop_service](../../services/backend/app/services/sop_service.py)、[sop_compiler](../../services/backend/app/services/sop_compiler.py) | 把节点、边和条件编译成技能说明；发布后通过技能路径安装。这里的图不是一个独立的持久工作流执行器 |
| MCP、渠道与工具策略 | [MCP 同步](../../services/backend/app/services/mcp_config_sync_service.py)、[渠道配置](../../services/backend/app/services/channel_config_service.py)、[工具权限](../../services/backend/app/services/tool_permissions.py) | 平台声明需按运行时翻译下发；`engine_enforces_policy` 判断适配器是否覆写写策略方法，只是接入能力判断，不是对每次执行的现场证明 |
| 记忆 | [memory_service](../../services/backend/app/services/memory_service.py)、[写入记录](../../services/backend/app/models/memory_write_record.py) | 读写实例工作区记忆、记录写入、构造记忆上下文。它面向员工的长期工作信息；KB 面向可检索共享资料，run event 面向执行历史 |
| 定时与外部回调 | [实例定时执行器](../../services/backend/app/services/instance_schedule_runner.py)、[实例计划](../../services/backend/app/services/instance_schedule_service.py)、[Webhook 投递](../../services/backend/app/services/webhook_delivery.py) | 平台计划可触发一轮工作；外发 Webhook 通知外部订阅者。它们与本轮 SSE 是否有浏览器订阅无关 |
| 信任、质量、绩效与追踪 | [信任 API](../../services/backend/app/api/trust.py)、[质量 API](../../services/backend/app/api/portal/quality.py)、[绩效 API](../../services/backend/app/api/performance.py)、[追踪服务](../../services/backend/app/services/agent_trace_service.py) | 信任与授权、交付评估、聚合指标和逐轮执行轨迹回答不同问题。排某次失败优先看单轮事件与模型调用归属，不从总体评分反推原因 |

**一个常见的接入误判：** MCP 服务器配置出现在平台里，只说明这条配置存在。要分开验证 [mcp_tool_service](../../services/backend/app/services/mcp_tool_service.py) 的列举/测试工具、[mcp_config_sync_service](../../services/backend/app/services/mcp_config_sync_service.py) 的配置同步，以及员工实际执行时的权限与结果。渠道也是如此：[channel_config_service](../../services/backend/app/services/channel_config_service.py) 把读取时的敏感字段遮盖、写配置和安装渠道插件做成不同操作。管理页能读到配置，不能证明外部渠道已收发消息。

## 把这些能力放回“生成报告”的例子

假设分析员需要一份说明材料、一套报告格式和一个查询工具：说明材料可以进入知识库，报告格式及操作指引可以做成技能，外部查询工具可以通过 MCP 接入。每项能力都需要完成自身的权限、安装或连接检查；这些配置不会因为写了一个任务描述就自动齐全。

执行期间的文本和工具过程保存在 run 事件中；形成的文件需要登记并能实际下载；验收结果再回答“报告是否符合要求”。如果要把一套步骤重复使用，SOP 会把步骤、连线和条件编译成技能说明，发布后经技能路径安装。

后续排查也按这个顺序：查不到资料看知识绑定与检索，调用不到工具看同步与权限，报告没出现看文件与产物登记。一次模型回复“已完成”，不足以代替这些实际结果。
