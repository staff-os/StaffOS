# 06 模型网关：同一个模型请求，谁付费、谁记账

[系列首页](README.md) · 上篇：[协作与能力模块](05-domains.md) · 下篇：[数据、部署与诊断](07-operations.md)

员工生成报告时，可能需要模型帮助理解资料、拟定步骤或生成文字。LLM Proxy 就是这些模型请求的代理：识别是谁在调用，选择对应凭证，把请求发给目标模型服务，再处理返回结果和用量。

这里有两份容易混淆的凭证。**代理 token** 用来向 StaffOS 证明调用主体；**上游 Key** 用来向模型服务证明调用资格。员工请求代理时带前者，代理查配置后取得后者。[独立的代理服务](../../services/llm-proxy/app/main.py) 把这些规则放在一个入口处理。

## 凭证选择是一棵决策树

![模型代理先区分平台和员工，再选择系统或创建者个人凭证](diagram/model-gateway@2x.png)

先看上方是平台自身还是员工实例发起调用。走员工分支时，再按配置选择系统 Key 或创建者的个人 Key；下方才进入协议适配和调用。[查看 SVG 原图](diagram/model-gateway.svg)。

入口是 [proxy.py](../../services/llm-proxy/app/proxy.py) 的 `llm_proxy`，路径为 `/{provider}/{path:path}`。它先提取代理 token，再区分调用主体：

| 调用主体 | 配置选择与结果 | 归属 |
|---|---|---|
| 平台自身 | 配置了平台专用 key 且校验通过，`_handle_platform_request` 选该 provider 的有效 `SystemLlmKey`，检查系统额度 | `user_id`、`instance_id` 均为空；不应伪装成某个员工的消费 |
| 员工，使用系统 Key | `_resolve_instance` 找实例；优先读 `InstanceProviderConfig.key_source`，没有实例配置再查创建者的 `UserLlmConfig`，再缺省用 `org`。此分支选系统 Key | 按实例、创建者及系统 Key 关联。`org` 是兼容用的值，不表示这里按请求者组织挑了一把密钥 |
| 员工，使用个人 Key | 读取**实例创建者**对此 provider 的 `UserLlmKey`；实例级 `base_url`、`api_type` 可覆盖个人配置 | 消费属于该实例及创建者，并非当前在浏览器里提问的人 |

当前 token、轮换宽限内的旧 token 和兼容凭据有不同匹配条件。修改轮换逻辑需同时核对[后端生成/轮换逻辑](../../services/backend/app/services/instance_gateway_token.py)与代理的 `_resolve_instance`。缺代理凭证是 401，缺目标系统或个人 Key 可为 404，系统额度用尽是 429：它们都可能表现为“模型没答”，但应该修的配置不同。

举个例子：用户 A 创建了分析员，配置为使用个人 Key；用户 B 获得访问权后请它写报告。按当前解析逻辑，代理仍查 A 的个人 Key，因为代码使用的是 `instance.created_by`。B 是这次提问的人，但不会因提问自动成为代理选择的凭证所有者。

另外，`provider` 表示要连接哪类模型提供方；`base_url` 是上游地址；`api_type` 表示按哪种接口格式通信。选择模型时如果这几项不匹配，可能出现“凭证存在，但请求格式或地址不对”的问题。

## 上游转发与流式语义

“协议适配”可以理解为把同一个请求换成目标服务要求的格式。普通文本、工具调用参数、结束原因和用量字段，都可能需要转换。请求成功与字段转换正确是两项需要分别验证的结果。

`_forward` 在解析主体和凭据后选择转发路径。普通 HTTP 分支重建上游认证头，区分 `_handle_non_stream` 和 `_handle_stream`；后者在输出过程中提取 SSE 的用量信息。Gemini 分支还要处理消息、工具 schema、结束原因和用量的协议映射；改工具调用不能只验证纯文本回答。Codex CLI 分支则调用[本地适配器](../../services/llm-proxy/app/codex_cli.py)，等待 CLI 结果，再按兼容协议组装响应或事件。**输出格式同是 SSE，不代表每个分支都实时转发模型的 token。**

## 额度怎样检查，用量怎样保存

先区别两个同名词：认证 token 是访问凭证；用量里的 token 是模型处理文本的计数单位。`total_tokens` 记录的是后者。

`_check_quota` 汇总这把系统 Key 已记录的 `LlmUsageLog.total_tokens`，与上限比较；`_record_usage` 再记录当前调用的用量。这个过程是“先看累计用量，再决定能否进入”。

例如仅剩少量额度时，两条并发请求都可能在新用量记入前通过检查。由当前的先查后记方式，可以推知它没有为每个进行中的请求预先锁定一份额度。用量又依赖上游返回的字段，因此缺用量记录也不能单独证明模型没有执行。

[代理 ORM](../../services/llm-proxy/app/models.py) 只映射所需共享表；[后端用量模型](../../services/backend/app/models/llm_usage_log.py) 和 [Alembic 迁移](../../services/backend/alembic/) 才是修改表结构时也必须核对的地方。排查用户的一次聊天，优先用 [agent_trace_service](../../services/backend/app/services/agent_trace_service.py) 的归属逻辑关联 run 和模型调用；不应把相近时刻的所有消费都算在这轮对话头上。

**验证入口：** [平台主体](../../services/llm-proxy/tests/test_proxy_platform_principal.py)、[用量](../../services/llm-proxy/tests/test_proxy_usage.py)、[Gemini 协议](../../services/llm-proxy/tests/test_proxy_gemini.py) 和 [追踪](../../services/llm-proxy/tests/test_proxy_trace.py) 各覆盖不同合同。`GET /health` 只返回该代理进程可响应，不会替你测试上游凭证、额度或网络。

在“生成报告”的例子里，一轮 run 可能对应多次模型调用。排查时先用运行追踪确认哪些调用属于这一轮，再看每次调用的主体、结果和用量，才能判断问题发生在凭证选择、上游调用还是后续工具执行。
