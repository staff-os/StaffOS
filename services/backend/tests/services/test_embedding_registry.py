"""内置模型的注册表与解析层 —— 两档之间怎么选，以及怎么接进 `embedding._resolve`。

不需要 bge 权重也能全跑：需要权重才有意义的断言在 `test_onnx_embedding.py`，
纯哈希袋的性质在 `test_hash_embedding.py`。

这里最要紧的一条是**平台内部检索零配置可用**。旧实现把 `model=None` 解析成「任意
一条 SystemLlmKey 的 base_url」，那是对话端点，拼出来的 `/v1/embeddings` 只会 404 ——
线上那次「发一条 hi 等一分钟」的病灶就在这一档。
"""

import pytest

from app.services.knowledge import embedding, hash_embedding as he, local_embedding as le, onnx_embedding as oe

# ── 注册表 ────────────────────────────────────────────────


def test_fallback_is_always_available():
    """哈希袋无依赖、无权重，任何部署下都必须可用 —— 它是「一定有向量可用」的保证。"""
    assert le.get(le.FALLBACK_MODEL) is not None
    assert le.get(le.FALLBACK_MODEL).available()
    assert le.FALLBACK_MODEL in [m.name for m in le.available_models()]


def test_default_prefers_semantic_over_lexical():
    """权重在就该用 bge，不在才轮到哈希袋。反过来等于白下载。"""
    assert le.default_model().name == (
        oe.MODEL_NAME if oe.available() else he.MODEL_NAME
    )


def test_default_falls_back_when_weights_missing(monkeypatch):
    """权重缺失（离线构建、镜像裁剪、下载失败）不该让内置 embedding 整个失效。"""
    monkeypatch.setattr(oe, "available", lambda: False)
    assert le.default_model().name == he.MODEL_NAME
    assert oe.MODEL_NAME not in [m.name for m in le.available_models()]


def test_unavailable_models_are_not_listed(monkeypatch):
    """不可用的档不出现在内部视图里。

    注意这是**内部**视图（运维、测试）。给用户的下拉只有 default_model() 一条，
    见 test_public_label_hides_the_tiering。
    """
    monkeypatch.setattr(oe, "available", lambda: False)
    assert [m.name for m in le.available_models()] == [he.MODEL_NAME]


def test_public_label_hides_the_tiering():
    """对外只有一条，名字里不能露出是哪一档。

    「用了 bge 还是退到了哈希袋」是部署状态，不是用户要做的选择。下拉里出现两个都叫
    「内置」的选项，除了制造困惑没有任何用处。
    """
    assert "bge" not in le.PUBLIC_LABEL.lower()
    assert "hash" not in le.PUBLIC_LABEL.lower()
    assert le.PUBLIC_LABEL not in (he.LABEL, oe.LABEL)


def test_is_builtin_recognizes_both_tiers():
    assert le.is_builtin(he.MODEL_NAME)
    assert le.is_builtin(oe.MODEL_NAME)
    assert not le.is_builtin("BAAI/bge-m3")
    assert not le.is_builtin(None)


def test_dispatch_by_name_ignores_default():
    """显式点名哪一档就用哪一档 —— 知识库存的是具体模型名，不能被 default 顶掉，
    否则同一个库里会混进两种维度的向量。"""
    assert len(le.embed("测试", he.MODEL_NAME)) == he.DIM


def test_model_names_are_frozen():
    """模型名一旦发布就不能改：知识库把它存进 embedding_model，改名等于让存量向量
    失去归属。换算法要加新名字让两代共存。"""
    assert he.MODEL_NAME == "builtin-hash-v1"
    assert oe.MODEL_NAME == "builtin-bge-small-zh-v1.5"


def test_tiers_have_distinct_dimensions():
    """两档维度必须不同名也不同值 —— 相同的话维度过滤就分不开两代向量了。"""
    assert he.DIM != oe.DIM


# ── 与下载脚本的一致性 ────────────────────────────────────


def test_sha256_manifest_matches_fetch_script():
    """运行时的校验清单与下载脚本的闸门必须同值。

    两处分开写是有原因的（脚本要能在没装依赖的环境里独立跑），但它们说的必须是同一
    份文件 —— 不然会出现「下载脚本放行、运行时说校验不过」这种自相矛盾。
    """
    import importlib.util
    import pathlib

    # embedding.py 在 <repo>/services/backend/app/services/knowledge/ 下
    script = (
        pathlib.Path(embedding.__file__).resolve().parents[5]
        / "scripts" / "fetch_embedding_model.py"
    )
    assert script.exists(), f"下载脚本不在预期位置：{script}"

    spec = importlib.util.spec_from_file_location("_fetch_embedding_model", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.FILES == oe.EXPECTED_SHA256


# ── 接进 embedding 服务 ───────────────────────────────────


@pytest.mark.asyncio
async def test_resolve_uses_builtin_when_model_is_empty():
    """平台内部检索（能力画像）零配置可用 —— 线上 404 的病灶就在这一档。"""
    resolved = await embedding._resolve(None, None, None)
    assert resolved is not None
    assert resolved.is_builtin
    assert resolved.model == le.default_model().name
    assert resolved.dimensions == le.default_model().dim


@pytest.mark.asyncio
async def test_resolve_honours_explicit_builtin_name():
    """显式选了哪一档就解析成哪一档，不因为另一档更好就替换。"""
    resolved = await embedding._resolve(None, he.MODEL_NAME, None)
    assert resolved is not None
    assert resolved.is_builtin
    assert resolved.model == he.MODEL_NAME
    assert resolved.dimensions == he.DIM


@pytest.mark.asyncio
async def test_resolve_rejects_a_named_tier_that_cannot_run(monkeypatch):
    """某个 KB 存着 bge，但权重没拉到 —— 抛 EmbeddingError 走降级，别硬换另一档。

    换档更糟：那个库里存的是 512 维向量，拿 256 维的 query 去比只会得到一堆错的距离。
    抛出来则由调用方退回 ILIKE，少一路召回但结果是对的。
    """
    monkeypatch.setattr(oe, "available", lambda: False)
    with pytest.raises(embedding.EmbeddingError, match="权重缺失"):
        await embedding._resolve(None, oe.MODEL_NAME, None)


@pytest.mark.asyncio
async def test_builtin_path_never_touches_the_network(monkeypatch):
    async def _boom(*a, **kw):
        raise AssertionError("内置模型不该发任何请求")

    monkeypatch.setattr(embedding, "_embed_remote", _boom)

    query_vec = await embedding.embed_query(None, "域名备案")
    batch = await embedding.embed_batch(None, ["第一段", "第二段"])

    expected_dim = le.default_model().dim
    assert len(query_vec) == expected_dim
    assert len(batch) == 2 and all(len(v) == expected_dim for v in batch)


@pytest.mark.asyncio
async def test_builtin_query_and_batch_agree():
    """同一段文本走 query 与 batch 两条路必须得到同一个向量，否则入库与检索对不上。"""
    text = "应急响应流程"
    q = await embedding.embed_query(None, text)
    (b,) = await embedding.embed_batch(None, [text])
    assert q == b


@pytest.mark.asyncio
async def test_builtin_is_not_subject_to_cooldown():
    """内置模型不联网、不会失败，冷却对它没有意义，更不该被别人的冷却拦下。"""
    embedding.reset_cooldown()
    # 伪造一条「这个 key 在冷却」的状态：内置路径必须无视它
    embedding._cooldown.fail(f"|{le.default_model().name}", "别人踩出来的")
    assert await embedding.embed_query(None, "还是要能算出来")
    embedding.reset_cooldown()
