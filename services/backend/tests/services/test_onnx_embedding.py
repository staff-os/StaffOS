"""内置语义模型（bge-small-zh-v1.5 int8 ONNX）。

权重不进版本库，所以除了少数几条纯元信息的断言，其余用例在权重缺失时整体跳过 ——
CI 拉不到 ModelScope 也不该让这个文件变红。

这里真正要锁的是**池化方式**。bge 系列用 CLS pooling，用成 mean pooling 不会报错，
只会让相似度整体劣化 —— 那种错误不会出现在任何日志里，只能靠固定文本对的相似度区间
盯住。区间给得比实测值宽（实测：相关 0.79 / 同义改写 0.73 / 无关 0.41），量化误差和
onnxruntime 版本差异不该让它们变红，但换错池化一定会。
"""

import math

import pytest

from app.services.knowledge import local_embedding as le, onnx_embedding as oe

pytestmark = pytest.mark.skipif(
    not oe.available(),
    reason="bge 权重不在（scripts/fetch_embedding_model.py 未跑过）",
)


def _cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))  # 都是单位向量


# ── 向量性质 ──────────────────────────────────────────────


def test_dimension_matches_declared():
    """声明的维度与实际产出必须一致：``_resolve`` 拿它填 KB 的 embedding_dim，
    对不上会让入库记录的维度是错的。"""
    assert len(oe.embed("网络安全")) == oe.DIM


def test_vector_is_l2_normalized():
    vec = oe.embed("应急响应流程与处置")
    assert math.isclose(math.sqrt(sum(v * v for v in vec)), 1.0, rel_tol=1e-5)


def test_is_deterministic():
    assert oe.embed("威胁情报") == oe.embed("威胁情报")


def test_batch_of_one_equals_single():
    """单元素批次没有 padding，必须逐位相同。"""
    text = "域名备案查询"
    (batched,) = oe.embed_many([text])
    assert oe.embed(text) == batched


def test_batching_stays_within_numerical_noise():
    """长短混排的批次里，padding 在 int8 下会带来约 0.99 的差异（不是 1.0）。

    这是可接受的：相关与无关的差距在 0.4 量级，0.01 的抖动改变不了排序。但阈值必须
    卡在「噪声」这一侧 —— 掉到 0.9 以下就说明 attention_mask 没起作用，padding 真的
    参与了语义，那是 bug 不是噪声。
    """
    texts = ["安全", "网络安全漏洞扫描与渗透测试的完整流程说明", "备案"]
    batched = oe.embed_many(texts)
    for text, vec in zip(texts, batched):
        assert _cos(vec, oe.embed(text)) > 0.98


# ── 语义质量（锁池化方式）────────────────────────────────


def test_identical_text_is_maximally_similar():
    text = "负责域名 whois 查询与 ICP 备案核验"
    assert _cos(oe.embed(text), oe.embed(text)) > 0.999


def test_paraphrase_scores_high():
    """词面几乎不重合的同义改写 —— 这正是哈希袋做不到、值得为它引入模型的那一类。"""
    a = oe.embed("域名备案查询")
    b = oe.embed("网站备案号怎么查")
    assert _cos(a, b) > 0.6


def test_related_beats_unrelated_by_a_clear_margin():
    query = oe.embed("域名备案查询")
    related = oe.embed("负责域名 whois 查询与 ICP 备案核验")
    unrelated = oe.embed("为财务部门做月度报表的合并与对账")
    assert _cos(query, related) > 0.65
    assert _cos(query, unrelated) < 0.6
    # 差距要够大，否则打分时相关与不相关会挤在一起分不开
    assert _cos(query, related) - _cos(query, unrelated) > 0.2


def test_beats_hash_embedding_on_paraphrase():
    """引入这个模型的理由，用一条测试说清楚。"""
    from app.services.knowledge import hash_embedding as he

    a, b = "域名备案查询", "网站备案号怎么查"
    assert _cos(oe.embed(a), oe.embed(b)) > _cos(he.embed(a), he.embed(b)) + 0.3


# ── 与注册表、下载脚本的一致性 ────────────────────────────


def test_is_the_default_builtin_when_weights_present():
    """权重在就该用它，而不是继续用哈希袋。"""
    assert le.default_model().name == oe.MODEL_NAME
    assert le.default_model().dim == oe.DIM


def test_registered_in_available_models():
    names = [m.name for m in le.available_models()]
    assert oe.MODEL_NAME in names
    # 哈希袋无依赖无权重，任何情况下都该在
    assert le.FALLBACK_MODEL in names


def test_registry_dispatches_by_name():
    """按名字取到的必须是这一档，不能被 default 顶掉。"""
    assert le.embed("测试", oe.MODEL_NAME) == oe.embed("测试")
    assert len(le.embed("测试", le.FALLBACK_MODEL)) != oe.DIM
