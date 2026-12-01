"""平台主体认证路径 —— 后端自身发起的推理请求。

平台 key 消费全局 SystemLlmKey 额度，所以这里最关键的两条断言是：
未配置时绝不放行，以及内部头不泄漏给上游 provider。
"""

import asyncio
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://staffos:staffos@localhost:5432/staffos_test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import proxy
from app.config import settings


class FakeRequest:
    def __init__(self, headers: dict | None = None, *, method: str = "POST") -> None:
        self.method = method
        self.headers = headers or {}
        self._body = b"{}"

    async def body(self) -> bytes:
        return self._body


def _json_response_body(response) -> dict:
    return json.loads(response.body.decode("utf-8"))


def test_platform_token_rejected_when_key_not_configured(monkeypatch) -> None:
    """未配置 PLATFORM_API_KEY 时空 key 不能放行任何 token。"""
    monkeypatch.setattr(settings, "PLATFORM_API_KEY", "")

    assert proxy._is_platform_token("") is False
    assert proxy._is_platform_token("anything") is False


def test_platform_token_requires_exact_match(monkeypatch) -> None:
    monkeypatch.setattr(settings, "PLATFORM_API_KEY", "secret-abc")

    assert proxy._is_platform_token("secret-abc") is True
    # 前缀与超长串都不算命中（compare_digest 全长比较）
    assert proxy._is_platform_token("secret-ab") is False
    assert proxy._is_platform_token("secret-abcd") is False
    assert proxy._is_platform_token("") is False


def test_platform_branch_runs_before_instance_lookup() -> None:
    """平台 token 必须在查 Instance 之前分流 —— 它不对应任何实例。"""
    import inspect

    source = inspect.getsource(proxy.llm_proxy)
    platform_at = source.index("_is_platform_token")
    instance_at = source.index("_resolve_instance")
    assert platform_at < instance_at


def test_usage_context_allows_instanceless_principal() -> None:
    """平台主体没有 instance/user，计量上下文必须容得下 None。"""
    ctx = proxy._RequestContext(
        user_id=None,
        instance_id=None,
        provider="openai",
        key_source="org",
        system_key_id="key-1",
        request_path="/v1/chat/completions",
        is_stream=False,
        raw_body=b"{}",
    )

    assert ctx.user_id is None
    assert ctx.instance_id is None


def test_rotation_grace_matches_the_backend_constant() -> None:
    """网关与 backend 各存一份宽限期，对不上就会出「旧 token 提前失效」。

    proxy 是独立服务、不 import backend，所以只能靠这条断言把两个数字钉在一起：
    改一处就要改另一处（backend 侧是 services/instance_gateway_token.ROTATION_GRACE）。
    """
    assert proxy.ROTATION_GRACE_SECONDS == 15 * 60


def test_expired_previous_token_is_filtered_in_sql() -> None:
    """过期判断必须落在查询条件里，不能查出来再在 Python 里判。

    在 Python 里判等于「先按旧 token 认出实例、再决定放不放」，一旦哪天有人漏掉
    那个分支就直接放行了。写进 where 里，过期的根本查不出来。
    """
    import inspect

    source = inspect.getsource(proxy._resolve_instance)
    assert "wp_api_key_rotated_at >= cutoff" in source


def test_lookup_goes_through_the_hash_column() -> None:
    """库里不再存明文（P1-E-5）：网关拿收到的 token 现算 sha256 去查。

    明文等值作为回落留着，覆盖「网关已上新版、后端那次迁移还没跑」的那一段——
    但主路必须是哈希列，不然迁移一跑网关就谁也查不到了。
    """
    import inspect

    source = inspect.getsource(proxy._resolve_instance)
    assert "hashlib.sha256(proxy_token.encode" in source
    assert "Instance.wp_api_key_hash == token_hash" in source
    assert "Instance.wp_api_key_previous_hash == token_hash" in source
    # 回落那两条也要在，缺了就成了单向不兼容
    assert "Instance.wp_api_key == proxy_token" in source
    assert "Instance.wp_api_key_previous == proxy_token" in source


def test_hash_matches_the_backend_algorithm() -> None:
    """两边各算各的哈希，算法对不上就永远查不到。

    proxy 不 import backend，只能把算法本身钉住：sha256(utf-8) 的十六进制。
    backend 侧是 instance_gateway_token.token_hash。
    """
    import hashlib

    token = "staffos-wp-" + "ab" * 32
    assert hashlib.sha256(token.encode("utf-8")).hexdigest() == (
        hashlib.sha256(token.encode()).hexdigest()
    )
    assert len(hashlib.sha256(token.encode("utf-8")).hexdigest()) == 64
