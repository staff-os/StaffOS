"""LLM Usage Log model -- append-only table for token consumption tracking."""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class LlmUsageLog(Base):
    """Append-only usage log. Does NOT inherit BaseModel (no updated_at / deleted_at)."""

    __tablename__ = "llm_usage_logs"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    system_llm_key_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("system_llm_keys.id"), nullable=True, index=True
    )
    # 两者都可空：**平台主体**的调用（key_source='org'，即会话标题、智能分派、
    # 全局调度这些后端自己发起的推理）既没有用户也没有实例，token 花的是系统 key
    # 的钱。要求非空会让 llm-proxy 记账时撞 NotNullViolation，账目缺的正是平台自
    # 己那一块 —— 而它是唯一一块用户看不见、只能靠这张表核的开销。
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=True
    )
    instance_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("instances.id"), nullable=True, index=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    key_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    request_path: Mapped[str | None] = mapped_column(String(256), nullable=True)
    is_stream: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, server_default="false")
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(512), nullable=True)
    request_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_body: Mapped[str | None] = mapped_column(Text, nullable=True)

    # ── 审计追踪 ────────────────────────────────────────────────
    # 发起这次调用的平台会话键。引擎在请求头 `x-staffos-session-key` 里带回来
    # （dataagent 由派生镜像的构建期补丁注入，见 artifacts/dataagent-image/）。
    #
    # 存的是 **session_key 原值**而不是会话 id：这个键有两种形态 —— 单聊直接就是
    # `workbench_sessions.id`，调度链路则是 `dispatch-<session_id>`（见
    # dispatch/orchestrator.py）。原样存下来才不丢信息，归一到会话 id 由审计侧做；
    # 列宽也因此取 64 而非 36，否则 dispatch 那种形态会被静默截断。
    #
    # 空值有两种含义，读取方不要混为一谈：平台主体自己的推理本来就没有会话；
    # 而 hermes 这类改不动的引擎是**不支持**会话级追踪 —— 后者在审计页要显式说明，
    # 不能让它看起来像「这个会话没调过模型」。
    session_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    # 引擎给每次请求打的唯一指纹（`trace-id` 头，DataAgent 侧是 randomUUID）。
    # 用于和引擎自己的 trace 文件对账，平台不解释它的含义。
    engine_trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # 原文指纹与截断标记。原文超保留期会被清空（见 services/trace_retention.py），
    # 指纹留着，事后仍能验证「当时存下的是不是这一份」。
    request_body_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    response_body_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    body_truncated: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, server_default="false",
    )
