# 外部 API 设计 — 智能体作为服务

> 类比 Dify 的 API 设计，为 QwenPaw 智能体提供外部可调用的 HTTP API 接口。

## 1. 背景与目标

### 1.1 现状

当前 QwenPaw 智能体只能通过平台工作台 UI 或平台内部 API（需用户 JWT 认证）访问，外部系统无法直接调用智能体。通信链路：

```
用户 → 平台后端 API (JWT) → tunnel_adapter → WebSocket 隧道 → QwenPaw Bridge → Agent
```

### 1.2 目标

为外部系统提供标准化的 API 接口，使其能通过 API Key 认证直接调用智能体，支持流式（SSE）和阻塞两种响应模式，以及会话管理。

### 1.3 参考

- Dify API：`POST /v1/chat-messages`（streaming/blocking）、`GET /v1/conversations`、`GET /v1/messages`、`DELETE /v1/conversations/:id`
- 认证：`Authorization: Bearer {api_key}`，每应用一个 Key

## 2. 整体架构

```
外部调用方
  │  Authorization: Bearer staffos-xxxx
  ▼
平台后端 /api/v1/external/*
  │  1. API Key 认证 → 解析出 Instance
  │  2. 创建/复用 WorkbenchSession (kind=external)
  │  3. 调用 tunnel_adapter.send_chat_request()
  │  4. 隧道消息 → Dify 风格 SSE 事件转换
  ▼
WebSocket 隧道 → QwenPaw Bridge → Agent
```

## 3. 数据模型

### 3.1 新增 Model: `InstanceApiKey`

每实例可生成多个 API Key（不同用途/调用方可独立管理）。

```python
# app/models/instance_api_key.py

class InstanceApiKey(BaseModel):
    __tablename__ = "instance_api_keys"
    __table_args__ = (
        Index(
            "uq_instance_api_keys_key_hash_active",
            "key_hash",
            unique=True,
            postgresql_where="deleted_at IS NULL",
        ),
    )

    instance_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("instances.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    # 人类可读标签，如 "ERP 集成" / "CRM Webhook"
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    # Key 前缀（前 12 字符），用于列表展示，如 "staffos-abc123"
    key_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    # SHA-256 哈希，从不存储明文
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False,
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None,
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, server_default="true", default=True, nullable=False,
    )
```

**Key 格式**：`staffos-{48 位十六进制}`（共 55 字符），存储时只保留 SHA-256 哈希和前 12 字符前缀。

### 3.2 WorkbenchSession 扩展

复用现有 `WorkbenchSession` 模型，新增 `external` 会话类型：

- `kind` 字段新增枚举值 `external`
- `workspace_id` 对外部会话使用实例绑定的 workspace（如无则创建一个 "API 访问" 专用 workspace）
- `conversation_id` 字段对外暴露为 Dify 风格的 `conversation_id`

## 4. API 端点设计

### 4.1 认证

所有外部 API 端点使用 `Authorization: Bearer staffos-{hex}` 认证，由 `get_instance_from_api_key()` 依赖解析出对应的 `Instance`。

所有对话端点接受可选的 `Idempotency-Key` 头，见 4.4。

### 4.2 端点清单

| 方法 | 路径 | 功能 |
|------|------|------|
| POST | `/api/v1/external/chat-messages` | 发送消息，返回流式或阻塞响应。可带 `Idempotency-Key` |
| POST | `/api/v1/external/chat-messages/{task_id}/stop` | 停止生成 |
| GET | `/api/v1/external/conversations` | 列出会话 |
| GET | `/api/v1/external/messages` | 获取消息历史 |
| POST | `/api/v1/external/approvals/{request_id}` | 回一条工具审批（批准/拒绝） |
| DELETE | `/api/v1/external/conversations/{conversation_id}` | 删除会话 |

### 4.3 请求/响应格式

#### POST /api/v1/external/chat-messages

**请求体**：

```json
{
  "query": "你好，请帮我分析一下这个数据",
  "user": "external-user-001",
  "conversation_id": "",
  "response_mode": "streaming",
  "inputs": {},
  "approval_level": "smart"
}
```

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `query` | string | 是 | 用户消息内容 |
| `user` | string | 是 | 终端用户标识（由调用方提供） |
| `conversation_id` | string | 否 | 会话 ID，空则新建会话 |
| `response_mode` | string | 是 | `streaming`（SSE）或 `blocking` |
| `inputs` | object | 否 | 额外上下文变量 |
| `approval_level` | string | 否 | 工具审批档位 `off` / `smart` / `strict`，缺省沿用智能体自身配置。非法值丢弃不报错 |

**流式响应**（`response_mode: streaming`）：

```
data: {"event":"message","task_id":"xxx","message_id":"xxx","answer":"你好"}

data: {"event":"agent_thought","task_id":"xxx","thought":"让我想想..."}

data: {"event":"tool_called","task_id":"xxx","tool":"staffos_knowledge","call_id":"xxx","arguments":"..."}

data: {"event":"tool_result","task_id":"xxx","call_id":"xxx","result":"..."}

data: {"event":"approval_required","task_id":"xxx","request_id":"ap-1","tool":"shell","severity":"HIGH","summary":"rm -rf /tmp/build","params_text":"rm -rf /tmp/build","expires_at":"2026-09-11T10:20:00+00:00"}

data: {"event":"approval_resolved","task_id":"xxx","request_id":"ap-1","status":"approved","scope":"exact"}

data: {"event":"message_end","task_id":"xxx","conversation_id":"xxx","message_id":"xxx"}
```

**阻塞响应**（`response_mode: blocking`）：

```json
{
  "message_id": "xxx",
  "conversation_id": "xxx",
  "answer": "完整的回复内容...",
  "created_at": 1699999999
}
```

#### GET /api/v1/external/conversations

```
GET /api/v1/external/conversations?user=external-user-001&limit=20
```

**响应**：

```json
{
  "data": [
    {
      "id": "conv-xxx",
      "name": "数据分析对话",
      "inputs": {},
      "created_at": 1699999999,
      "updated_at": 1699999999
    }
  ],
  "has_more": false
}
```

#### GET /api/v1/external/messages

```
GET /api/v1/external/messages?conversation_id=conv-xxx&limit=20
```

#### DELETE /api/v1/external/conversations/{conversation_id}

软删除会话。

### 4.4 幂等键

集成方的重试是常态：网关 502、连接超时、调度器重投。默认每一次都会真的跑一轮
——扣一轮 token、发一次外部动作、在会话里多出一条回复。带上 `Idempotency-Key` 头
即可要求「同一个键只真的跑一轮」。

```
POST /api/v1/external/chat-messages
Authorization: Bearer staffos-xxx
Idempotency-Key: order-20260911-42
```

作用域是 `(api_key_id, user, key 的 SHA-256)`：同一个实例发给不同集成方的 Key 各算
各的，同一把 Key 服务的不同终端用户也各算各的。

| 命中情况 | 行为 |
|---|---|
| 首次 | 正常跑，键落 `in_flight`，收尾转 `completed` 并存下回复 |
| 重放已完成的键 | 直接回放上一次的回复，**不碰引擎**，响应带 `Idempotent-Replay: true`。形状跟着本次请求的 `response_mode` 走 |
| 上一次还在跑 | 409 `errors.external.idempotency_in_flight`，稍后重试 |
| 同键不同请求体 | 409 `errors.external.idempotency_payload_mismatch`。回放旧结果会把调用方的 bug 藏起来 |
| 这一轮失败 / 被叫停 | 键释放（软删），下次重试真的重跑 |

键 24 小时过期：过期的占位不再挡路（上一次多半烂尾没人来收），过期的完成记录也不再
回放，当作一次新调用。

实现：`app/models/external_idempotency_key.py`、`app/services/external_idempotency.py`。
唯一性用部分唯一索引（`WHERE deleted_at IS NULL`），插入本身就是那把锁。

## 5. SSE 事件映射

隧道消息类型到 Dify 风格 SSE 事件的映射：

| 隧道消息类型 | SSE 事件 | 说明 |
|-------------|----------|------|
| `CHAT_RESPONSE_CHUNK` | `message` | 文本增量 |
| `CHAT_RESPONSE_THINKING` | `agent_thought` | 思考过程 |
| `CHAT_RESPONSE_TOOL` | `tool_called` | 工具调用开始 |
| `CHAT_RESPONSE_TOOL_RESULT` | `tool_result` | 工具调用结果 |
| `CHAT_RESPONSE_APPROVAL` | `approval_required` / `approval_resolved` | 工具审批：无 `status` 是待办，有则是结论 |
| `CHAT_RESPONSE_DONE` | `message_end` | 消息结束 |
| `CHAT_RESPONSE_ERROR` | `error` | 错误 |

## 6. API Key 管理端点

管理端点使用用户 JWT 认证（非 API Key），挂在现有 Portal 路由下：

| 方法 | 路径 | 功能 |
|------|------|------|
| GET | `/api/v1/instances/{instance_id}/api-keys` | 列出实例的 API Key |
| POST | `/api/v1/instances/{instance_id}/api-keys` | 创建 API Key |
| DELETE | `/api/v1/instances/{instance_id}/api-keys/{key_id}` | 吊销 API Key |

创建时返回完整 Key（仅一次），后续只展示前缀。

## 7. 实现步骤

### 步骤 1：数据模型 + 迁移 ✓

- 新增 `app/models/instance_api_key.py` — `InstanceApiKey` 模型
- `WorkbenchSession.kind` 的 `SessionKind` 枚举新增 `external`
- Alembic 迁移文件：`alembic/versions/544b5501d2e0_add_instance_api_keys_table_and_.py`

### 步骤 2：认证依赖 ✓

- 新增 `app/core/api_key_auth.py` — `get_instance_from_api_key()` 依赖
- API Key 格式校验 → SHA-256 哈希 → 查库 → 返回 Instance
- 更新 `last_used_at`

### 步骤 3：外部 API 路由 ✓

- 新增 `app/api/external.py` — 外部 API 路由
- `chat-messages` 端点：创建/复用 session → 调用 `tunnel_adapter.send_chat_request()` → SSE 事件转换
- `stop` 端点：调用 `tunnel_adapter.send_chat_cancel()`
- `conversations` / `messages` / `delete` 端点：基于 WorkbenchSession 查询
- 注册到 `app/api/router.py`

### 步骤 4：API Key 管理路由 ✓

- 新增 `app/api/portal/instance_api_keys.py` — Key 管理 CRUD
- 挂载到 Portal 路由，需实例 admin 权限

### 步骤 5：前端 — API 访问 Tab ✓

- `AgentEditPanel` 新增 `api` Tab
- Key 列表（名称、前缀、最后使用时间、状态）
- 创建 Key 弹窗（名称输入 → 创建 → 展示完整 Key + curl 示例）
- 吊销 Key 按钮（二次确认）
- i18n 词条已同步（zh-CN / en-US）

### 步骤 6：内部运行记账 ✓（2026-09-11）

外部调用与工作台单聊落同一本账。**对外的 SSE 格式一字未改**，只是每一帧多走一条
内部通道。

- 每轮一条 `AgentRun`，`trigger=external`（`RunTrigger` 新增取值，前端 `agent-events.ts`
  与管理端标签同步），过程事件落 `agent_run_events`
- 用量取自 `chat.response.done` / `chat.response.error` 的 `usage`，失败的轮次照记；
  引擎不报时按字符数兜底，与工作台同口径。会话级 `budget_tokens` 的轮间门禁据此
  才真的生效（此前恒为 0）
- 帧翻译复用 `app/services/tunnel_stream_consumer.py::apply_chat_frame`，不新增副本
- 流式改由 `RunStreamHub` + `spawn_pump` 驱动：调用方断开 SSE 只掉一个订阅者，
  引擎照常跑完、事件照常落库。无人值守的集成尤其需要这条
- 回复经 `workbench_service.persist_agent_reply` 落库并挂 `run_id`；正文为空也写
  一条占位消息，否则这一轮的工具与思考事件在历史里反查不到
- `/runs/{id}/abort` 的取消事件被消费循环认了，run 记 `aborted`；取消收尾
  `settle_cancelled_run` 由工作台与外部 API 共用一份
- 测试：`tests/api/test_external_api_runs.py`

未覆盖（下一步）：轮内预算门禁 `InTurnBudgetGuard` 未接；`/chat-messages/{task_id}/stop`
只送 `CHAT_CANCEL`，run 最终按引擎回的 `done` 记成 completed 而非 aborted。

### 步骤 7：工具审批不再被吞 ✓（2026-09-11）

引擎请求工具审批时会**阻塞**等人拍板。这条链路此前把 `chat.response.approval` 整帧
丢掉：调用方看到一段静默，然后是超时（默认 600 秒）后的收尾，审计里也查不到这一轮
卡在哪个工具上。

- `chat.response.approval` 翻成 `approval_required` / `approval_resolved` 两个 SSE
  事件吐给调用方，`request_id` 是回审批用的句柄
- 同一帧落进 `agent_run_events`（`approval.required` / `approval.resolved`），日志
  审计里能看到这一轮卡在哪个工具、最后怎么了
- 帧翻译收口到 `tunnel_stream_consumer.apply_approval_frame`，工作台、定时任务、
  编排、外部 API 共用一份。此前只有工作台自己那份认得这种帧，另外三条全是静默丢弃
- 新增 `POST /approvals/{request_id}`：决定经隧道直送引擎的审批服务，不走对话通道
  （那会排在它要解开的那条请求后面）。作用域就是 Key 解析出的实例
- 请求可带 `approval_level`：无人值守的集成没人守在屏幕前点同意，让引擎按档位
  自己裁决比阻塞到超时强
- 测试：`tests/api/test_external_api_approval.py`

未覆盖：blocking 模式收不到审批事件，遇到需要审批的工具只能等引擎超时自裁——
无人值守场景请用 streaming，或显式声明 `approval_level`。

### 步骤 8：幂等键 ✓（2026-09-11）

见 4.4。三段式与 DataAgent 应用中心同构：`reserve` 抢占位（唯一索引即锁）→
`bind_run` 把 `run_id` 记上 → `complete` 写回结果 / `release` 失败时软删释放。

- 新表 `external_idempotency_keys`，迁移 `38dd5814999d`
- 抢占放在会话创建与用户消息落库**之前**：重复调用不该先制造出这些副作用再被拒
- 收尾三处出口都接上了：正常完成 → `completed`；失败、被 abort、进程关闭 → 释放
- `get_instance_from_api_key` 拆出 `get_api_key_context`，幂等要按「哪把 Key」分账；
  既有端点签名不变，也没有多查一次库
- 测试：`tests/api/test_external_api_idempotency.py`

未覆盖：过期记录只在被撞上时顺手清掉，没有后台清理任务，表会长期留存已完成的行。

## 8. 安全考量

- API Key 明文仅在创建时返回一次，之后只存哈希
- Key 前缀用于展示，不泄露完整 Key
- 支持 Key 过期时间（可选）
- 支持 Key 吊销（`is_active=False`）
- 实例删除时级联软删除 Key
- 审批放行是有副作用的动作，`POST /approvals/{request_id}` 与对话端点同一把 Key 鉴权；作答条数与长度设上限（8 条 / 2000 字符），免得成为往引擎塞任意大 payload 的旁路
- 限流：后续可加 per-key 限流（第一期不做）
