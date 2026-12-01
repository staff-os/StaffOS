"""知识库召回 -> 引用来源（citation.added）的端到端验证。

覆盖 qwenpaw 链路：bridge 在工具结果帧上透传 ``payload.kb_hits``，后端按文档去重
聚合成 Citation 并发 citation.added；事件持久化后可经 /messages 回放，保证历史会话
重新打开时引用来源仍然渲染。
"""

import json

import pytest

from app.services.tunnel.protocol import TunnelMessageType as T


def _parse_sse(text: str) -> list[dict]:
    out = []
    for block in text.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                out.append(json.loads(line[len("data: "):]))
    return out


def _kb_hit(
    doc_id: str, title: str, ordinal: int, snippet: str, content: str | None = None,
) -> dict:
    """bridge ``_kb_hits_from_output`` 抽取后的精简命中形态。"""
    hit = {
        "document_id": doc_id,
        "document_title": title,
        "snippet": snippet,
        "chunk_ordinal": ordinal,
        "kb_id": "kb-1",
    }
    if content is not None:
        hit["content"] = content
    return hit


_DOC_A = "洛阳中关村-3家链主企业信息-企业信息表.xlsx"
_DOC_B = "广昌达新材料-供应商名录.csv"


def _tool_frames(kb_hits: list[dict], call_id: str = "c1") -> list[tuple]:
    """一次 staffos_knowledge search 调用的隧道帧序列。"""
    return [
        (T.CHAT_RESPONSE_TOOL, {
            "call_id": call_id,
            "name": "staffos_knowledge",
            "arguments": json.dumps({"action": "search", "q": "广昌达 营业额"}),
        }),
        (T.CHAT_RESPONSE_TOOL_RESULT, {
            "call_id": call_id,
            "ok": True,
            "latency_ms": 12,
            "result": "{\"code\":0,\"data\":{\"hits\":[...]}}",
            "kb_hits": kb_hits,
        }),
    ]


@pytest.mark.asyncio
async def test_chat_emits_kb_citations_from_tool_result(
    portal_client, workbench_session_fixture, mock_tunnel_chat_messages,
):
    """命中按文档去重后发 citation.added：多段命中标注段数，单段标注分段位置。"""
    mock_tunnel_chat_messages([
        *_tool_frames([
            _kb_hit("d1", _DOC_A, 3, "广昌达新材料技术服务（深圳）股份有限公司",
                    content="广昌达新材料技术服务（深圳）股份有限公司，营业额 30000-50000 万元。"),
            _kb_hit("d1", _DOC_A, 7, "营业额 30000-50000 万元"),
            _kb_hit("d2", _DOC_B, 0, "上游供应商名录"),
        ]),
        (T.CHAT_RESPONSE_CHUNK, {"content": "根据知识库数据，营业额为 3-5 亿元。"}),
    ])
    resp = await portal_client.post(
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
        json={"message": "广昌达营业额是多少"},
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)

    cites = [e["citation"] for e in events if e["type"] == "citation.added"]
    # 同一文档的两段命中合并为一条引用，不同文档各占一条。
    assert [c["title"] for c in cites] == [_DOC_A, _DOC_B]
    assert all(c["source_type"] == "kb" for c in cites)
    assert cites[0]["location"] == "命中 2 段"
    assert cites[1]["location"] == "分段 #1"
    # 点击展开展示的正文优先取召回文本块 content，无 content 时回退高亮 snippet。
    assert cites[0]["snippet"].endswith("30000-50000 万元。")
    assert cites[1]["snippet"] == "上游供应商名录"
    # kb_id 透传，前端据此生成"跳转至知识库"链接。
    assert all(c["kb_id"] == "kb-1" for c in cites)


@pytest.mark.asyncio
async def test_kb_citations_deduped_across_multiple_searches(
    portal_client, workbench_session_fixture, mock_tunnel_chat_messages,
):
    """同一 run 内多次检索命中同一文档时，引用只出现一次。"""
    mock_tunnel_chat_messages([
        *_tool_frames([_kb_hit("d1", _DOC_A, 3, "第一次检索")], call_id="c1"),
        *_tool_frames([
            _kb_hit("d1", _DOC_A, 5, "第二次检索命中同一文档"),
            _kb_hit("d2", _DOC_B, 1, "新文档"),
        ], call_id="c2"),
        (T.CHAT_RESPONSE_CHUNK, {"content": "汇总完毕。"}),
    ])
    resp = await portal_client.post(
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
        json={"message": "查两次"},
    )
    events = _parse_sse(resp.text)
    titles = [e["citation"]["title"] for e in events if e["type"] == "citation.added"]
    assert titles == [_DOC_A, _DOC_B]


@pytest.mark.asyncio
async def test_failed_kb_tool_emits_no_citation(
    portal_client, workbench_session_fixture, mock_tunnel_chat_messages,
):
    """工具失败（ok=false）时不产出引用。"""
    mock_tunnel_chat_messages([
        (T.CHAT_RESPONSE_TOOL_RESULT, {
            "call_id": "c1", "ok": False, "error": "kb unreachable",
            "kb_hits": [_kb_hit("d1", _DOC_A, 0, "不应出现")],
        }),
        (T.CHAT_RESPONSE_CHUNK, {"content": "检索失败。"}),
    ])
    resp = await portal_client.post(
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
        json={"message": "查"},
    )
    events = _parse_sse(resp.text)
    assert [e for e in events if e["type"] == "citation.added"] == []


@pytest.mark.asyncio
async def test_kb_citations_replayed_from_history(
    portal_client, workbench_session_fixture, mock_tunnel_chat_messages,
):
    """citation.added 已持久化：/messages 回放事件里带引用，历史会话可重建。"""
    mock_tunnel_chat_messages([
        *_tool_frames([_kb_hit("d1", _DOC_A, 3, "命中正文")]),
        (T.CHAT_RESPONSE_CHUNK, {"content": "答案。"}),
    ])
    chat = await portal_client.post(
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
        json={"message": "广昌达"},
    )
    assert chat.status_code == 200
    # 断言限定在本次 run：同一 session 下可能残留其它用例产生的历史 run。
    run_id = next(
        e["run_id"] for e in _parse_sse(chat.text) if e["type"] == "run.started"
    )

    resp = await portal_client.get(
        f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/messages",
    )
    assert resp.status_code == 200
    replayed = [
        ev for ev in resp.json()["data"]["runs"][run_id]["events"]
        if ev["type"] == "citation.added"
    ]
    assert len(replayed) == 1
    assert replayed[0]["citation"]["title"] == _DOC_A
