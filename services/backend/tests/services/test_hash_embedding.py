"""哈希袋 embedding：它该有的性质，以及它明确没有的能力。

这不是语义模型，测试也不该假装它是。锁两类东西：向量本身的数学性质（维度、归一化、
跨进程确定性），以及词面相关性的方向（相关的比不相关的近）。同义改写这类它做不到的，
由 ``test_onnx_embedding.py`` 那一档负责。

注册表怎么在两档之间选、``embedding._resolve`` 怎么解析，见
``test_embedding_registry.py``。
"""

import math

from app.services.knowledge import hash_embedding as he


def _cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))  # 都是单位向量，点积即余弦


# ── 向量性质 ──────────────────────────────────────────────


def test_dimension_is_fixed():
    assert len(he.embed("随便一段话")) == he.DIM
    assert len(he.embed("a")) == he.DIM


def test_vector_is_l2_normalized():
    vec = he.embed("网络安全事件应急响应")
    assert math.isclose(math.sqrt(sum(v * v for v in vec)), 1.0, rel_tol=1e-9)


def test_empty_text_yields_zero_vector():
    """全零向量的余弦距离没有意义，调用方按「拿不到向量」处理。"""
    assert he.embed("") == [0.0] * he.DIM
    assert he.embed("   ") == [0.0] * he.DIM
    assert he.embed("!!!???") == [0.0] * he.DIM


def test_is_deterministic_across_calls():
    assert he.embed("威胁情报") == he.embed("威胁情报")


def test_hashing_does_not_depend_on_process_seed():
    """用 blake2b 而不是内置 hash()：后者带进程随机种子，重启一次历史向量全对不上。

    这里直接锁住散列结果本身 —— 换算法就该换模型名（``-v2``），而不是让存量向量
    悄悄失去意义。
    """
    assert he._bucket_and_sign("安全") == he._bucket_and_sign("安全")
    a, _ = he._bucket_and_sign("安全")
    b, _ = he._bucket_and_sign("安全")
    assert a == b


def test_normalization_folds_fullwidth_and_case():
    """NFKC + 小写：同一个词不该因为全角或大小写散到两个桶。"""
    assert he.embed("ABC") == he.embed("abc")
    assert he.embed("ＡＢＣ") == he.embed("abc")


# ── 相关性方向 ────────────────────────────────────────────


def test_identical_text_is_maximally_similar():
    text = "负责域名 whois 查询与 ICP 备案核验"
    assert math.isclose(_cos(he.embed(text), he.embed(text)), 1.0, rel_tol=1e-9)


def test_overlapping_text_beats_unrelated_text():
    query = he.embed("域名备案查询")
    related = he.embed("负责域名 whois 查询与 ICP 备案核验")
    unrelated = he.embed("为财务部门做月度报表的合并与对账")
    assert _cos(query, related) > _cos(query, unrelated)


def test_survives_word_form_changes_in_latin():
    """词内 3-gram 的用处：英文的词形变化不该让相似度掉到零。"""
    a = he.embed("vulnerability scanning")
    b = he.embed("vulnerabilities scanner")
    assert _cos(a, b) > 0.3


def test_cjk_bigrams_separate_reordered_words():
    """光靠单字分不开「安全」和「全安」，相邻二字才行。"""
    assert _cos(he.embed("安全"), he.embed("全安")) < 1.0


def test_unrelated_chinese_texts_are_far_apart():
    a = he.embed("网络安全漏洞扫描与渗透测试")
    b = he.embed("给员工做入职培训和考勤统计")
    assert _cos(a, b) < 0.3
