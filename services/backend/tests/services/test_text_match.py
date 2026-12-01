"""中文友好的轻量文本匹配 —— 知识库检索、分诊召回、消息路由共用。"""

from app.services import text_match
from app.services.knowledge import document_service


def test_tokenize_splits_cjk_into_bigrams():
    assert text_match.tokenize("域名备案") == ["域名", "名备", "备案"]


def test_tokenize_keeps_single_cjk_char_runs():
    assert text_match.tokenize("查 A 域") == ["查", "域"]


def test_tokenize_keeps_ascii_words_and_digits():
    got = text_match.tokenize("查 whois 和 2024 年 a 的记录")
    assert "whois" in got
    assert "2024" in got
    # 单字母噪声被丢弃
    assert "a" not in got


def test_tokenize_dedups_preserving_order():
    assert text_match.tokenize("报表报表") == ["报表", "表报"]


def test_tokenize_handles_empty_input():
    assert text_match.tokenize("") == []
    assert text_match.tokenize(None) == []


def test_coverage_score_ranges_and_miss():
    terms = text_match.tokenize("域名备案")
    assert text_match.coverage_score("域名备案查询工具", terms) == 1.0
    # 部分命中落在 (0.5, 1.0) 区间
    partial = text_match.coverage_score("域名解析", terms)
    assert 0.5 < partial < 1.0
    assert text_match.coverage_score("完全无关", terms) == 0.0
    assert text_match.coverage_score("任何文本", []) == 0.0


def test_coverage_score_is_case_insensitive():
    terms = text_match.tokenize("whois")
    assert text_match.coverage_score("WHOIS lookup", terms) == 1.0


def test_chinese_query_scores_above_zero():
    """回归：早先按空格切词，整句中文永远切不出可匹配的词，打分恒为 0。"""
    terms = "把上季度数据做成报表".lower().split()
    assert text_match.coverage_score("季度报表生成器", terms) == 0.0

    terms = text_match.tokenize("把上季度数据做成报表")
    assert text_match.coverage_score("季度报表生成器", terms) > 0.0


def test_knowledge_search_shares_the_same_implementation():
    """document_service 不应再有自己的分词副本。"""
    assert document_service._tokenize_query is text_match.tokenize
    assert document_service._keyword_score is text_match.coverage_score
