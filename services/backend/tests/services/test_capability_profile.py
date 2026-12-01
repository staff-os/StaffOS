"""能力画像的纯逻辑与降级路径。"""

import pytest

from app.services.triage import capability_profile as cp


def test_parse_tags_tolerates_dirty_json():
    assert cp._parse_tags('["a", " b ", 1]') == ["a", "b", "1"]
    assert cp._parse_tags("not json") == []
    assert cp._parse_tags('{"a": 1}') == []
    assert cp._parse_tags(None) == []


def test_dedup_is_case_insensitive_and_keeps_first_spelling():
    assert cp._dedup(["Whois", "whois", "备案"], 10) == ["Whois", "备案"]
    assert cp._dedup(["a", "b", "c"], 2) == ["a", "b"]


def test_clean_line_collapses_newlines_and_truncates():
    assert cp._clean_line(" 安全\n分析 ") == "安全 分析"
    assert cp._clean_line(" 安全\n分析 ", 3) == "安全 "
    assert cp._clean_line(None) == ""


def test_source_hash_is_stable_and_input_sensitive():
    a = cp._compute_source_hash("名称：小安")
    assert a == cp._compute_source_hash("名称：小安")
    assert a != cp._compute_source_hash("名称：小安 ")


def test_template_summary_flattens_source_text():
    src = cp.ProfileSource("名称：小安\n定位：安全分析", ["安全"])
    assert cp._template_summary(src) == "名称：小安 定位：安全分析"


@pytest.mark.asyncio
async def test_generate_summary_falls_back_to_template_when_llm_unavailable(
    monkeypatch,
):
    async def _no_llm(*args, **kwargs):
        return None

    monkeypatch.setattr(cp.llm_internal, "chat_json", _no_llm)

    src = cp.ProfileSource("名称：小安\n技能：whois 查询", ["whois"])
    summary, keywords, degraded = await cp._generate_summary(None, src)

    assert summary == "名称：小安 技能：whois 查询"
    assert keywords == ["whois"]
    # LLM 没给出东西 —— 这份画像不该被当成定稿，上游恢复后要能自动重算
    assert degraded is True


@pytest.mark.asyncio
async def test_generate_summary_merges_llm_keywords_ahead_of_template(monkeypatch):
    async def _llm(*args, **kwargs):
        return {"summary": "擅长域名与备案信息核查", "keywords": ["域名", "whois"]}

    monkeypatch.setattr(cp.llm_internal, "chat_json", _llm)

    src = cp.ProfileSource("名称：小安", ["whois", "备案"])
    summary, keywords, degraded = await cp._generate_summary(None, src)

    assert degraded is False
    assert summary == "擅长域名与备案信息核查"
    # LLM 关键词在前，模板关键词兜后，且大小写不敏感去重
    assert keywords == ["域名", "whois", "备案"]


@pytest.mark.asyncio
async def test_generate_summary_ignores_malformed_llm_fields(monkeypatch):
    async def _llm(*args, **kwargs):
        return {"summary": "", "keywords": "不是数组"}

    monkeypatch.setattr(cp.llm_internal, "chat_json", _llm)

    src = cp.ProfileSource("名称：小安", ["whois"])
    summary, keywords, degraded = await cp._generate_summary(None, src)

    # 字段脏但 LLM 确实答了：算生成成功，只是内容退回模板
    assert degraded is False
    assert summary == "名称：小安"
    assert keywords == ["whois"]


@pytest.mark.asyncio
async def test_embed_failure_degrades_to_none(monkeypatch):
    async def _boom(*args, **kwargs):
        raise RuntimeError("embedding backend down")

    monkeypatch.setattr(cp.embedding, "embed_batch", _boom)

    assert await cp._embed(None, "文本") is None
