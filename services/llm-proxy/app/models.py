"""Minimal DB models for LLM Proxy - read-only views of backend tables.

Only declares columns that the proxy actually reads/writes.
Schema is owned by services/backend; this service never runs migrations.
"""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def not_deleted(model):
    return model.deleted_at.is_(None)


class Instance(Base):
    __tablename__ = "instances"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    proxy_token: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    # 明文列：迁移（P1-E-5）之后是空的，只为「网关先于后端上线」的那一小段留着。
    wp_api_key: Mapped[str | None] = mapped_column(String(96), unique=True, nullable=True)
    # 轮换宽限期内仍然认的上一把 token，见 backend 的 instance_gateway_token
    wp_api_key_previous: Mapped[str | None] = mapped_column(String(96), nullable=True)
    # 查实例用的哈希列。网关只需要「按收到的 token 找到实例」，不需要原值——
    # 原值由后端从 *_enc 密文列解出来写进实例配置，那把钥匙不在网关手里。
    wp_api_key_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    wp_api_key_previous_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    wp_api_key_rotated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_by: Mapped[str] = mapped_column(String(36), nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SystemLlmKey(Base):
    __tablename__ = "system_llm_keys"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    api_key: Mapped[str] = mapped_column(Text, nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    api_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    system_token_limit: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    skip_ssl_verify: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    allowed_models: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    default_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)



class InstanceProviderConfig(Base):
    __tablename__ = "instance_provider_configs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    instance_id: Mapped[str] = mapped_column(String(36), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    key_source: Mapped[str] = mapped_column(String(16), nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    api_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserLlmConfig(Base):
    __tablename__ = "user_llm_configs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    key_source: Mapped[str] = mapped_column(String(16), nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserLlmKey(Base):
    __tablename__ = "user_llm_keys"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    api_key: Mapped[str] = mapped_column(Text, nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    api_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    skip_ssl_verify: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LlmUsageLog(Base):
    __tablename__ = "llm_usage_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    system_llm_key_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    instance_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt_tokens: Mapped[int] = mapped_column(default=0)
    completion_tokens: Mapped[int] = mapped_column(default=0)
    total_tokens: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    key_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    request_path: Mapped[str | None] = mapped_column(String(256), nullable=True)
    is_stream: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    status_code: Mapped[int | None] = mapped_column(nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(512), nullable=True)
    request_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_body: Mapped[str | None] = mapped_column(Text, nullable=True)

    # 审计追踪列。schema 归 services/backend 所有，这里只是网关要写的那几列的镜像，
    # 改动必须与 backend/app/models/llm_usage_log.py 同步。
    session_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    engine_trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_body_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    response_body_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    body_truncated: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false",
    )
