"""上游失败冷却：连着调不通的东西，不该每次都完整等一遍超时。

现场是这样的：一次分诊里 ``ensure_profiles`` 给 4 个 AI 员工补画像，默认模型每次
返回 ``content: null``（各约 11s），embedding 端点每次 404，用户对着「思考中」等了
将近一分钟，最后拿到的还是纯关键词匹配的结果 —— 那一分钟里没有一次尝试有过成功的
可能。所以这里锁三件事：冷却真的拦得住、能自己恢复、以及**不该**被它拦的那些链路
确实没被拦。
"""

import pytest

from app.services import llm_internal
from app.services.knowledge import embedding
from app.services.triage import capability_profile as cp
from app.services.upstream_cooldown import Cooldown

# ── 冷却器本身 ────────────────────────────────────────────


def test_first_call_is_never_blocked():
    cd = Cooldown("t", cooldown_s=60)
    assert cd.blocked("k") is None


def test_failure_blocks_and_carries_the_reason():
    cd = Cooldown("t", cooldown_s=60)
    cd.fail("k", "404 Not Found")
    assert cd.blocked("k") == "404 Not Found"


def test_cooldown_is_per_key():
    """一个端点配错了不该把别的也熄掉。"""
    cd = Cooldown("t", cooldown_s=60)
    cd.fail("bad", "boom")
    assert cd.blocked("bad") == "boom"
    assert cd.blocked("good") is None


def test_expiry_reopens_for_a_probe():
    """冷却一到期就放行 —— 那一次是探测，成不成由它自己决定。"""
    cd = Cooldown("t", cooldown_s=0.0)
    cd.fail("k", "boom")
    assert cd.blocked("k") is None


def test_success_clears_immediately():
    cd = Cooldown("t", cooldown_s=60)
    cd.fail("k", "boom")
    cd.ok("k")
    assert cd.blocked("k") is None


def test_reset_clears_everything():
    cd = Cooldown("t", cooldown_s=60)
    cd.fail("a", "boom")
    cd.fail("b", "boom")
    cd.reset()
    assert cd.blocked("a") is None and cd.blocked("b") is None


# ── 内部推理 ──────────────────────────────────────────────


def test_config_failures_do_not_cool_down():
    """配置类失败连 HTTP 都没发，本来就是毫秒级返回，冷却对它们没意义。"""
    assert llm_internal.LlmFailure.no_model not in llm_internal._COOLDOWN_FAILURES
    assert llm_internal.LlmFailure.no_proxy_url not in llm_internal._COOLDOWN_FAILURES
    assert llm_internal.LlmFailure.no_platform_key not in llm_internal._COOLDOWN_FAILURES
    assert (
        llm_internal.LlmFailure.incompatible_protocol
        not in llm_internal._COOLDOWN_FAILURES
    )


def test_bad_json_does_not_cool_down_the_whole_model():
    """模型对着某个 prompt 没按格式答，换个调用点未必重现 —— 别拿它熄掉整个模型。"""
    assert llm_internal.LlmFailure.not_json not in llm_internal._COOLDOWN_FAILURES


def test_transport_failures_cool_down():
    for failure in (
        llm_internal.LlmFailure.timeout,
        llm_internal.LlmFailure.unreachable,
        llm_internal.LlmFailure.rejected,
        llm_internal.LlmFailure.bad_shape,
    ):
        assert failure in llm_internal._COOLDOWN_FAILURES


@pytest.mark.asyncio
async def test_second_call_skips_the_http_round_trip(monkeypatch):
    """第一次超时之后，第二次直接返回同一个归因，不再发请求。"""
    llm_internal.reset_cooldown()
    target = llm_internal.InternalLlmTarget(
        api_key="k", provider="openai", model="m", proxy_url="http://proxy",
    )

    async def _resolve(_db):
        return target, None

    calls = {"n": 0}

    class _Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **kw):
            calls["n"] += 1
            raise llm_internal.httpx.ConnectTimeout("too slow")

    monkeypatch.setattr(llm_internal, "resolve_target_ex", _resolve)
    monkeypatch.setattr(llm_internal.httpx, "AsyncClient", _Client)

    first = await llm_internal.chat_completion_ex(None, "sys", "hi")
    second = await llm_internal.chat_completion_ex(None, "sys", "hi")

    assert first == (None, llm_internal.LlmFailure.timeout)
    # 归因原样奉还：调用方拼给用户的降级文案不该因为「这次是被冷却挡下的」而变含糊
    assert second == (None, llm_internal.LlmFailure.timeout)
    assert calls["n"] == 1

    llm_internal.reset_cooldown()


@pytest.mark.asyncio
async def test_null_content_cools_down_too(monkeypatch):
    """``content: null`` 是 HTTP 200，但每次都等满一遍推理，正是现场那一分钟的来源。"""
    llm_internal.reset_cooldown()
    target = llm_internal.InternalLlmTarget(
        api_key="k", provider="openai", model="m", proxy_url="http://proxy",
    )

    async def _resolve(_db):
        return target, None

    calls = {"n": 0}

    class _Resp:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": None}}]}

    class _Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **kw):
            calls["n"] += 1
            return _Resp()

    monkeypatch.setattr(llm_internal, "resolve_target_ex", _resolve)
    monkeypatch.setattr(llm_internal.httpx, "AsyncClient", _Client)

    await llm_internal.chat_completion_ex(None, "sys", "hi")
    await llm_internal.chat_completion_ex(None, "sys", "hi")
    await llm_internal.chat_completion_ex(None, "sys", "hi")

    assert calls["n"] == 1

    llm_internal.reset_cooldown()


# ── embedding ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_embed_query_is_blocked_after_a_failure(monkeypatch):
    embedding.reset_cooldown()
    resolved = embedding._ResolvedEmbedding(base_url="http://x", model="bge")

    async def _resolve(*a, **kw):
        return resolved

    calls = {"n": 0}

    async def _inner(*a, **kw):
        calls["n"] += 1
        raise embedding.EmbeddingError("embedding 上游返回 404: Not Found")

    monkeypatch.setattr(embedding, "_resolve", _resolve)
    monkeypatch.setattr(embedding, "_embed_remote_inner", _inner)

    for _ in range(3):
        with pytest.raises(embedding.EmbeddingError):
            await embedding.embed_query(None, "查一下备案")

    assert calls["n"] == 1

    embedding.reset_cooldown()


@pytest.mark.asyncio
async def test_ingest_path_ignores_the_cooldown(monkeypatch):
    """入库一次失败就整篇留 NULL 向量、没有重试，必须真去调一次。"""
    embedding.reset_cooldown()
    resolved = embedding._ResolvedEmbedding(base_url="http://x", model="bge")

    async def _resolve(*a, **kw):
        return resolved

    calls = {"n": 0}

    async def _inner(*a, **kw):
        calls["n"] += 1
        raise embedding.EmbeddingError("embedding 上游返回 404: Not Found")

    monkeypatch.setattr(embedding, "_resolve", _resolve)
    monkeypatch.setattr(embedding, "_embed_remote_inner", _inner)

    for _ in range(3):
        with pytest.raises(embedding.EmbeddingError):
            await embedding.embed_batch(None, ["chunk"], respect_cooldown=False)

    assert calls["n"] == 3

    embedding.reset_cooldown()


@pytest.mark.asyncio
async def test_success_lifts_the_cooldown(monkeypatch):
    """管理端点一次「测试连接」成功就该立刻解除，不用干等它自然到期。"""
    embedding.reset_cooldown()
    resolved = embedding._ResolvedEmbedding(base_url="http://x", model="bge")

    async def _resolve(*a, **kw):
        return resolved

    state = {"fail": True}

    async def _inner(_resolved, texts):
        if state["fail"]:
            raise embedding.EmbeddingError("boom")
        return [[0.1, 0.2] for _ in texts]

    monkeypatch.setattr(embedding, "_resolve", _resolve)
    monkeypatch.setattr(embedding, "_embed_remote_inner", _inner)

    with pytest.raises(embedding.EmbeddingError):
        await embedding.embed_query(None, "q")

    # 冷却中：不发请求也失败
    with pytest.raises(embedding.EmbeddingError):
        await embedding.embed_query(None, "q")

    # 管理端「测试连接」走的是 _embed_remote，不受拦截，成功即解除
    state["fail"] = False
    assert await embedding._embed_remote(resolved, ["probe"])
    assert await embedding.embed_query(None, "q") == [0.1, 0.2]

    embedding.reset_cooldown()


# ── 画像补齐的预算 ────────────────────────────────────────


def test_ensure_budget_reserves_room_for_a_full_generation():
    """预算必须装得下完整的一次重算，否则最后一次能在 deadline 前一瞬起步、
    再花满一个超时 —— 那样「预算」形同虚设。"""
    assert cp._ENSURE_BUDGET_S > cp._LLM_TIMEOUT_S


class _EmptyDb:
    """ensure_profiles 只会向它要「已有画像」，一条都没有就全算缺失。"""

    @staticmethod
    async def execute(*a, **kw):
        class _R:
            def scalars(self):
                return self

            def all(self):
                return []

        return _R()


@pytest.mark.asyncio
async def test_ensure_profiles_stops_before_overrunning(monkeypatch):
    """剩余额度装不下下一次时就收手，而不是等它超出去。"""
    refreshed: list[str] = []
    clock = {"t": 0.0}

    async def _fake_refresh(_db, iid, **kw):
        refreshed.append(iid)
        # 每次都花掉一整个单次超时 —— 上游慢的时候就是这样
        clock["t"] += cp._LLM_TIMEOUT_S
        return None

    monkeypatch.setattr(cp, "refresh_profile", _fake_refresh)
    monkeypatch.setattr(cp.time, "monotonic", lambda: clock["t"])

    ids = [f"i{n}" for n in range(10)]
    await cp.ensure_profiles(_EmptyDb(), ids, budget_s=cp._LLM_TIMEOUT_S * 3)

    # 预算 3 份、每份花满 1 份：前 3 次起步时剩 3、2、1 份，最坏也正好花得完；
    # 第 4 次起步时预算已经见底，起步就意味着要超支 —— 这里收手
    assert refreshed == ["i0", "i1", "i2"]
    # 关键是「一份都不超」：旧判据（只看有没有超）会让第 4 次也起步，再花满一份，
    # 实际耗时 4 份 —— 用户等到的就是比预算还久的那段
    assert clock["t"] == cp._LLM_TIMEOUT_S * 3


@pytest.mark.asyncio
async def test_ensure_profiles_refreshes_nothing_without_budget(monkeypatch):
    """``budget_s=0``（确认门刷新）是「只读不重算」，不能因为改了判据就漏掉。"""
    refreshed: list[str] = []

    async def _fake_refresh(_db, iid, **kw):
        refreshed.append(iid)
        return None

    monkeypatch.setattr(cp, "refresh_profile", _fake_refresh)

    await cp.ensure_profiles(_EmptyDb(), ["i0"], budget_s=0.0)
    assert refreshed == []
