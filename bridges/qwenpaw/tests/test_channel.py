from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

PLUGIN_DIR = Path(__file__).resolve().parents[1]


def _run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


# ── manifest ─────────────────────────────────────────────────────────


def test_manifest_shape():
    manifest = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["id"] == "staffos"
    assert manifest["type"] == "channel"
    assert manifest["entry"]["backend"] == "main.py"
    assert (PLUGIN_DIR / manifest["entry"]["backend"]).exists()
    assert manifest["meta"]["channel"] == "staffos"


def test_plugin_registers_channel(plugin_module):
    recorded = {}

    class FakeApi:
        def register_channel(self, **kwargs):
            recorded.update(kwargs)

    plugin_module.plugin.register(FakeApi())
    assert recorded["channel_class"].channel == "staffos"
    field_names = {f["name"] for f in recorded["config_fields"]}
    assert {"api_url", "tunnel_url", "instance_id", "token"} <= field_names


# ── payload helpers ──────────────────────────────────────────────────


def test_extract_full_content_joins_all_roles(channel_module):
    messages = [
        {"role": "system", "content": "sys prompt"},
        {"role": "user", "content": "hello"},
        {"role": "user", "content": [{"type": "text", "text": "part1"}, "part2"]},
        {"role": "user", "content": ""},
    ]
    text = channel_module._extract_full_content(messages)
    assert text == "sys prompt\n\nhello\n\npart1\npart2"


def test_session_id_prefers_workspace(channel_module):
    assert channel_module._session_id_for("ws-1", "req-1") == "workspace:ws-1"
    assert channel_module._session_id_for("", "req-1") == "staffos:req-1"


def test_session_id_appends_platform_session_key(channel_module):
    # 平台会话 id 让同一 workspace 的并发对话落到各自的 QwenPaw 队列，
    # 前缀保持 workspace:<id> 以便按 workspace 整体清理。
    assert channel_module._session_id_for("ws-1", "req-1", "sess-9") == "workspace:ws-1:sess-9"
    assert channel_module._session_id_for("", "req-1", "sess-9") == "staffos:req-1"


def test_build_chat_payload_meta_carries_request_context(channel_module):
    payload = channel_module.build_chat_payload("req-1", "tr-1", [], "ws-1", True)
    assert payload["session_id"] == "workspace:ws-1"
    assert payload["meta"] == {"request_id": "req-1", "trace_id": "tr-1", "no_reply": True}


def test_build_chat_payload_uses_session_key(channel_module):
    payload = channel_module.build_chat_payload("req-1", "tr-1", [], "ws-1", False, "sess-9")
    assert payload["session_id"] == "workspace:ws-1:sess-9"


def test_build_chat_payload_carries_approval_level(channel_module):
    payload = channel_module.build_chat_payload(
        "req-1", "tr-1", [], "ws-1", False, "sess-9", "off",
    )
    assert payload["approval_level"] == "off"


def test_build_chat_payload_omits_empty_approval_level(channel_module):
    # 不带档位时字段必须缺席，否则会盖掉 agent.json 里的 approval_level。
    payload = channel_module.build_chat_payload("req-1", "tr-1", [], "ws-1", False)
    assert "approval_level" not in payload


# ── inbound ──────────────────────────────────────────────────────────


def test_handle_chat_request_enqueues_payload(channel, fake_client):
    queued = []
    channel.set_enqueue(queued.append)

    _run(channel._handle_chat_request("req-1", "tr-1", [{"role": "user", "content": "hi"}], "ws-1", False))

    assert len(queued) == 1
    assert queued[0]["request_id"] == "req-1"
    assert fake_client.done == []


def test_handle_chat_request_no_reply_sends_done_immediately(channel, fake_client):
    queued = []
    channel.set_enqueue(queued.append)

    _run(channel._handle_chat_request("req-2", "tr-2", [{"role": "user", "content": "ctx"}], "ws-1", True))

    assert len(queued) == 1
    assert fake_client.done == [("req-2", "tr-2")]
    assert "req-2" in channel._no_reply_ids


def test_handle_chat_request_without_enqueue_reports_error(channel, fake_client):
    _run(channel._handle_chat_request("req-3", "tr-3", [], "ws-1", False))
    assert fake_client.errors and fake_client.errors[0][0] == "req-3"


def test_handle_chat_request_keys_session_by_platform_session(channel):
    queued = []
    channel.set_enqueue(queued.append)

    _run(channel._handle_chat_request(
        "req-4", "tr-4", [{"role": "user", "content": "hi"}], "ws-1", False, "sess-9",
    ))

    assert queued[0]["session_id"] == "workspace:ws-1:sess-9"


def test_merge_requests_requeues_instead_of_dropping(channel):
    """批量 drain 出的请求必须逐条跑完，不能像上游默认实现那样静默丢弃。"""
    queued = []
    channel.set_enqueue(queued.append)
    batch = [
        {"request_id": "req-1", "session_id": "workspace:ws-1:s1"},
        {"request_id": "req-2", "session_id": "workspace:ws-1:s1"},
        {"request_id": "req-3", "session_id": "workspace:ws-1:s1"},
    ]

    merged = channel.merge_requests(batch)

    assert merged is batch[0]
    assert [p["request_id"] for p in queued] == ["req-2", "req-3"]


def test_merge_requests_single_item_is_passthrough(channel):
    queued = []
    channel.set_enqueue(queued.append)
    batch = [{"request_id": "req-1"}]

    assert channel.merge_requests(batch) is batch[0]
    assert queued == []
    assert channel.merge_requests([]) is None


def test_build_agent_request_from_native(channel):
    payload = {
        "messages": [{"role": "user", "content": "hello"}],
        "workspace_id": "ws-1",
        "session_id": "workspace:ws-1",
        "meta": {"request_id": "req-1", "trace_id": "tr-1", "no_reply": False},
    }
    request = channel.build_agent_request_from_native(payload)
    assert request.session_id == "workspace:ws-1"
    assert request.channel == "staffos"
    assert request.channel_meta["request_id"] == "req-1"
    assert request.input[0].text == "hello"
    # 没有档位时不能挂 request_context，让 agent.json 的默认值继续生效。
    assert not hasattr(request, "request_context")


def test_build_agent_request_injects_approval_level(channel):
    """审批档位要落到 request_context，QwenPaw 的三条工具链都从这里取。

    见 qwenpaw runtime/tool_guard.py 的 _guarded_tool_resolve_execution_level：
    request_context["approval_level"] 的优先级高于 agent.json。
    """
    payload = {
        "messages": [{"role": "user", "content": "hello"}],
        "workspace_id": "ws-1",
        "session_id": "workspace:ws-1",
        "meta": {"request_id": "req-1", "trace_id": "tr-1", "no_reply": False},
        "approval_level": "strict",
    }
    request = channel.build_agent_request_from_native(payload)
    assert request.request_context == {"approval_level": "strict"}


# ── outbound ─────────────────────────────────────────────────────────


def test_send_routes_chunk_by_meta(channel, fake_client):
    meta = {"request_id": "req-1", "trace_id": "tr-1"}
    _run(channel.send("whoever", "partial answer", meta))
    assert fake_client.chunks == [("req-1", "tr-1", "partial answer")]


def test_send_drops_no_reply_and_missing_context(channel, fake_client):
    channel._no_reply_ids.add("req-nr")
    _run(channel.send("x", "text", {"request_id": "req-nr", "trace_id": "t"}))
    _run(channel.send("x", "text", {}))
    assert fake_client.chunks == []


def test_reasoning_message_goes_to_thinking(channel, fake_client):
    event = SimpleNamespace(type="reasoning", text="thinking hard")
    meta = {"request_id": "req-1", "trace_id": "tr-1"}
    _run(channel.on_event_message_completed(None, "x", event, meta))
    assert fake_client.thinking == [("req-1", "tr-1", "thinking hard")]
    assert fake_client.chunks == []


def test_reasoning_streams_incremental_thinking(channel, fake_client):
    # BaseChannel 给的是累计文本，隧道 thinking 帧是追加语义，只能发增量。
    meta = {"request_id": "req-1", "trace_id": "tr-1"}
    _run(channel.on_streaming_start(None, "x", None, meta, "reasoning"))
    _run(channel.on_streaming_delta(None, "x", None, meta, "reasoning", "先看"))
    _run(channel.on_streaming_delta(None, "x", None, meta, "reasoning", "先看代码"))
    _run(channel.on_streaming_end(None, "x", None, meta, "reasoning", "先看代码再动手"))
    assert fake_client.thinking == [
        ("req-1", "tr-1", "先看"),
        ("req-1", "tr-1", "代码"),
        ("req-1", "tr-1", "再动手"),
    ]
    assert channel._thinking_sent == {}


def test_streaming_hooks_ignore_non_reasoning(channel, fake_client):
    # message 文本仍走 on_event_message_completed，避免和 send() 的段落分隔打架。
    meta = {"request_id": "req-1", "trace_id": "tr-1"}
    _run(channel.on_streaming_start(None, "x", None, meta, "message"))
    _run(channel.on_streaming_delta(None, "x", None, meta, "message", "final"))
    _run(channel.on_streaming_end(None, "x", None, meta, "message", "final answer"))
    assert fake_client.thinking == []
    assert fake_client.chunks == []


def test_streaming_enabled_and_only_reasoning_streamable(channel, channel_module):
    assert channel.streaming_enabled is True
    assert channel_module.StaffOSChannel._STREAMABLE_TYPES == frozenset({"reasoning"})


def test_process_completed_clears_thinking_stream_state(channel):
    meta = {"request_id": "req-1", "trace_id": "tr-1"}
    _run(channel.on_streaming_start(None, "x", None, meta, "reasoning"))
    _run(channel.on_streaming_delta(None, "x", None, meta, "reasoning", "half"))
    _run(channel._on_process_completed(None, "x", meta))
    assert channel._thinking_sent == {}


def test_normal_message_goes_to_chunk(channel, fake_client):
    event = SimpleNamespace(type="message", text="final answer")
    meta = {"request_id": "req-1", "trace_id": "tr-1"}
    _run(channel.on_event_message_completed(None, "x", event, meta))
    assert fake_client.chunks == [("req-1", "tr-1", "final answer")]


def _data_content(data: dict) -> SimpleNamespace:
    return SimpleNamespace(type="data", data=data)


def test_tool_call_message_goes_to_tool_frame(channel, fake_client):
    event = SimpleNamespace(
        type="plugin_call",
        content=[_data_content({
            "call_id": "c1",
            "name": "execute_shell_command",
            "arguments": '{"command": "ls /tmp"}',
        })],
    )
    meta = {"request_id": "req-1", "trace_id": "tr-1"}
    _run(channel.on_event_message_completed(None, "x", event, meta))
    # 最后一位是来源 kind：plugin_call 既是内建工具也是插件工具，引擎分不出来，
    # 留空交给平台按工具名细分（这条会被认成 Shell 命令）。
    assert fake_client.tools == [
        ("req-1", "tr-1", "c1", "execute_shell_command", '{"command": "ls /tmp"}', ""),
    ]
    assert fake_client.chunks == []


def test_mcp_tool_call_carries_its_kind(channel, fake_client):
    """MCP 工具走独立的消息类型，认得出来就带上 —— 平台据此打 MCP 标签。"""
    event = SimpleNamespace(
        type="mcp_tool_call",
        content=[_data_content({
            "call_id": "c2", "name": "list_prs", "arguments": "{}",
        })],
    )
    _run(channel.on_event_message_completed(
        None, "x", event, {"request_id": "req-1", "trace_id": "tr-1"},
    ))
    assert fake_client.tools == [
        ("req-1", "tr-1", "c2", "list_prs", "{}", "mcp"),
    ]


def test_tool_output_message_goes_to_tool_result_frame(channel, fake_client):
    channel._tool_started_at["c1"] = 0.0
    blocks = json.dumps([
        {"type": "text", "text": "line one"},
        {"type": "text", "text": "line two"},
    ])
    event = SimpleNamespace(
        type="plugin_call_output",
        content=[_data_content({"call_id": "c1", "name": "exec", "output": blocks})],
    )
    meta = {"request_id": "req-1", "trace_id": "tr-1"}
    _run(channel.on_event_message_completed(None, "x", event, meta))
    assert len(fake_client.tool_results) == 1
    res = fake_client.tool_results[0]
    assert res["call_id"] == "c1"
    assert res["ok"] is True
    assert res["result"] == "line one\nline two"
    assert res["latency_ms"] > 0
    assert fake_client.chunks == []


def test_tool_output_plain_string_passthrough(channel, fake_client):
    event = SimpleNamespace(
        type="mcp_tool_call_output",
        content=[_data_content({"call_id": "c2", "name": "t", "output": "Command failed with exit code 2."})],
    )
    _run(channel.on_event_message_completed(None, "x", event, {"request_id": "r", "trace_id": "t"}))
    assert fake_client.tool_results[0]["result"] == "Command failed with exit code 2."
    assert fake_client.tool_results[0]["kb_hits"] is None


def _kb_search_output(hits: list[dict]) -> str:
    """工具输出：ApiResponse JSON 包在单个 text content block 里（同 _wrap/_json_result）。"""
    payload = {"code": 200, "data": {"kb_id": "kb-1", "query": "q", "hits": hits, "mode": "hybrid"}}
    return json.dumps([{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}])


def test_knowledge_search_result_emits_kb_hits(channel, fake_client):
    hits = [
        {"document_id": "d1", "document_title": "运维手册", "snippet": "重启步骤",
         "content": "x" * 5000, "chunk_ordinal": 2, "score": 0.9},
        {"document_id": "d1", "document_title": "运维手册", "snippet": "回滚",
         "content": "y" * 5000, "chunk_ordinal": 5, "score": 0.7},
    ]
    event = SimpleNamespace(
        type="plugin_call_output",
        content=[_data_content({
            "call_id": "c1", "name": "staffos_knowledge",
            "output": _kb_search_output(hits),
        })],
    )
    _run(channel.on_event_message_completed(None, "x", event, {"request_id": "r", "trace_id": "t"}))
    kb_hits = fake_client.tool_results[0]["kb_hits"]
    assert kb_hits is not None
    # 正文保留但截断（供引用点击展开展示召回文本块），kb_id 随命中透传（跳转链接用）。
    assert all(len(h["content"]) == 2000 for h in kb_hits)
    assert all(h["kb_id"] == "kb-1" for h in kb_hits)
    assert [h["document_id"] for h in kb_hits] == ["d1", "d1"]
    assert kb_hits[0]["snippet"] == "重启步骤"


def test_non_knowledge_tool_carries_no_kb_hits(channel, fake_client):
    event = SimpleNamespace(
        type="plugin_call_output",
        content=[_data_content({
            "call_id": "c1", "name": "execute_shell_command",
            "output": _kb_search_output([{"document_id": "d1", "document_title": "x"}]),
        })],
    )
    _run(channel.on_event_message_completed(None, "x", event, {"request_id": "r", "trace_id": "t"}))
    assert fake_client.tool_results[0]["kb_hits"] is None


def test_kb_hits_from_output_helper(channel_module):
    f = channel_module._kb_hits_from_output
    # 非 search（无 hits）返回 None
    assert f(json.dumps([{"type": "text", "text": json.dumps({"code": 200, "data": {"id": "kb1"}})}])) is None
    # 非 JSON / 空返回 None
    assert f("not json") is None
    assert f(None) is None
    # metadata.document_name 透传（外部 Dify 命中缺 document_title 时的回退来源）
    out = f(_kb_search_output([
        {"document_id": "", "document_title": "", "snippet": "s", "chunk_ordinal": 0,
         "metadata": {"document_name": "外部文档"}},
    ]))
    assert out and out[0]["metadata"]["document_name"] == "外部文档"


def _model_str_output(payload: dict) -> str:
    """QwenPaw 生产实测的工具输出形态：ToolResponse 被 str() 成 pydantic
    model-str（非 JSON），内嵌 text 为 Python 字符串字面量。"""
    return f"content=[TextBlock(type='text', text={json.dumps(payload, ensure_ascii=False)!r})]"


def test_knowledge_search_model_str_output_emits_kb_hits(channel, fake_client):
    """生产回归：str() 化的 ToolResponse 同样能抽出 kb_hits（引用不显示的根因）。"""
    payload = {"code": 0, "data": {"query": "广昌达", "hits": [
        {"document_id": "d1", "document_title": "洛阳中关村-企业信息表.xlsx",
         "snippet": "广昌达新材料'技术服务'", "content": "z" * 5000, "chunk_ordinal": 153},
    ]}}
    event = SimpleNamespace(
        type="plugin_call_output",
        content=[_data_content({
            "call_id": "c1", "name": "staffos_knowledge",
            "output": _model_str_output(payload),
        })],
    )
    _run(channel.on_event_message_completed(None, "x", event, {"request_id": "r", "trace_id": "t"}))
    kb_hits = fake_client.tool_results[0]["kb_hits"]
    assert kb_hits is not None
    assert kb_hits[0]["document_title"] == "洛阳中关村-企业信息表.xlsx"
    assert len(kb_hits[0]["content"]) == 2000
    # 响应缺 kb_id 时命中不带该键（前端据此隐藏跳转链接）
    assert "kb_id" not in kb_hits[0]
    # 工具卡片展示的是内嵌 JSON 文本，而非 pydantic repr
    assert fake_client.tool_results[0]["result"].startswith("{")


def test_model_str_truncated_output_is_safe(channel_module):
    """model-str 被截断（text 字面量未闭合）时不炸、不产出命中。"""
    full = _model_str_output({"code": 0, "data": {"hits": [{"document_id": "d1"}]}})
    truncated = full[:60]
    assert channel_module._kb_hits_from_output(truncated) is None
    # 展示路径同样不炸，退回原文
    assert channel_module._tool_output_text(truncated) == truncated


def test_tool_frames_dropped_for_no_reply(channel, fake_client):
    channel._no_reply_ids.add("req-nr")
    event = SimpleNamespace(
        type="function_call",
        content=[_data_content({"call_id": "c1", "name": "t", "arguments": "{}"})],
    )
    _run(channel.on_event_message_completed(None, "x", event, {"request_id": "req-nr", "trace_id": "t"}))
    assert fake_client.tools == []


def test_content_progress_events_swallowed(channel, fake_client):
    data_event = SimpleNamespace(type="data", data={"name": "exec", "output": '[{"type":"text","text":"partial"}]'})
    text_event = SimpleNamespace(type="text", text="x")
    assert _run(channel.on_event_content(None, "x", data_event, {})) is True
    assert _run(channel.on_event_content(None, "x", text_event, {})) is False
    assert fake_client.chunks == []


def test_text_segments_separated_within_request(channel, fake_client):
    meta = {"request_id": "req-1", "trace_id": "tr-1"}
    _run(channel.send("x", "first paragraph", meta))
    _run(channel.send("x", "second paragraph", meta))
    assert fake_client.chunks == [
        ("req-1", "tr-1", "first paragraph"),
        ("req-1", "tr-1", "\n\nsecond paragraph"),
    ]
    # A fresh request starts clean again.
    _run(channel._on_process_completed(None, "x", meta))
    _run(channel.send("x", "next run", meta))
    assert fake_client.chunks[-1] == ("req-1", "tr-1", "next run")


def test_tool_output_text_helper(channel_module):
    f = channel_module._tool_output_text
    assert f(None) == ""
    assert f("plain") == "plain"
    assert f('[{"type":"thinking","thinking":"hm"},{"type":"text","text":"ok"}]') == "hm\nok"
    assert f({"a": 1}) == '{"a": 1}'
    long = "x" * 9000
    out = f(long)
    assert len(out) < 9000 and out.endswith("…(truncated)")


def test_process_completed_sends_done_once(channel, fake_client):
    meta = {"request_id": "req-1", "trace_id": "tr-1"}
    _run(channel._on_process_completed(None, "x", meta))
    assert fake_client.done == [("req-1", "tr-1")]


def test_process_completed_skips_done_for_no_reply(channel, fake_client):
    channel._no_reply_ids.add("req-nr")
    _run(channel._on_process_completed(None, "x", {"request_id": "req-nr", "trace_id": "t"}))
    assert fake_client.done == []
    assert "req-nr" not in channel._no_reply_ids


def test_consume_error_routes_via_channel_meta(channel, fake_client):
    request = SimpleNamespace(channel_meta={"request_id": "req-1", "trace_id": "tr-1"})
    _run(channel._on_consume_error(request, "x", "boom"))
    assert fake_client.errors == [("req-1", "tr-1", "boom")]


# ── tool approval ────────────────────────────────────────────────────


def _pending(request_id="ap-1", **extra):
    return SimpleNamespace(
        request_id=request_id,
        findings_count=1,
        created_at=1_700_000_000.0,
        timeout_seconds=240.0,
        extra=extra,
    )


def test_approval_notification_sends_structured_frame(channel, fake_client, approval_service):
    approval_service.pending["ap-1"] = _pending(
        tool_call={"id": "call-1", "name": "Bash", "input": {"command": "ls -la /root"}},
        display={"exact_target": "ls -la /root", "similar_target": "ls *"},
    )
    _run(channel.send_approval_notification(
        session_id="workspace:ws-1",
        user_id="u-1",
        request_id="ap-1",
        tool_name="Bash",
        severity="INFO",
        result_summary="- [INFO] sandbox unavailable",
        channel_meta={"request_id": "req-1", "trace_id": "tr-1"},
    ))

    # 审批正文不能混进回复文本，否则用户只看到一段无从操作的 markdown。
    assert fake_client.chunks == []
    assert len(fake_client.approvals) == 1
    frame = fake_client.approvals[0]
    assert frame["reply_to"] == "req-1"
    assert frame["request_id"] == "ap-1"
    assert frame["tool_name"] == "Bash"
    assert frame["severity"] == "INFO"
    assert frame["findings_count"] == 1
    assert frame["timeout_seconds"] == 240.0
    assert "ls -la /root" in frame["params_text"]
    assert frame["similar_target"] == "ls *"
    assert channel._approval_reply["ap-1"] == ("req-1", "tr-1")


def test_approval_notification_without_request_context_is_skipped(channel, fake_client, approval_service):
    approval_service.pending["ap-1"] = _pending()
    _run(channel.send_approval_notification(
        session_id="s", user_id="u", request_id="ap-1", tool_name="Bash",
        severity="HIGH", result_summary="risk", channel_meta={},
    ))
    assert fake_client.approvals == []
    assert fake_client.chunks == []


def test_approval_notification_survives_missing_pending(channel, fake_client, approval_service):
    _run(channel.send_approval_notification(
        session_id="s", user_id="u", request_id="ap-gone", tool_name="Bash",
        severity="HIGH", result_summary="risk",
        channel_meta={"request_id": "req-1", "trace_id": "tr-1"},
    ))
    frame = fake_client.approvals[0]
    assert frame["summary"] == "risk"
    assert "params_text" not in frame


def test_approval_decision_resolves_and_reports_status(channel, fake_client, approval_service):
    approval_service.pending["ap-1"] = _pending()
    channel._approval_reply["ap-1"] = ("req-1", "tr-1")

    _run(channel.handle_approval_decision({
        "request_id": "ap-1", "decision": "approve", "scope": "similar",
    }))

    request_id, decision, scope = approval_service.resolved[0]
    assert request_id == "ap-1"
    assert decision.value == "approved"
    assert scope.value == "similar"
    assert fake_client.approvals[-1] == {
        "reply_to": "req-1", "trace_id": "tr-1",
        "request_id": "ap-1", "status": "approved", "scope": "similar",
    }
    # 结论已回传，绑定关系随之释放
    assert "ap-1" not in channel._approval_reply


def test_approval_decision_deny_carries_no_scope(channel, fake_client, approval_service):
    approval_service.pending["ap-1"] = _pending()
    channel._approval_reply["ap-1"] = ("req-1", "tr-1")

    _run(channel.handle_approval_decision({"request_id": "ap-1", "decision": "deny"}))

    _, decision, scope = approval_service.resolved[0]
    assert decision.value == "denied"
    assert scope is None
    assert fake_client.approvals[-1]["status"] == "denied"
    assert "scope" not in fake_client.approvals[-1]


def test_approval_decision_on_expired_request_reports_expired(channel, fake_client, approval_service):
    channel._approval_reply["ap-1"] = ("req-1", "tr-1")
    _run(channel.handle_approval_decision({"request_id": "ap-1", "decision": "approve"}))
    assert fake_client.approvals[-1]["status"] == "expired"


def test_engine_side_timeout_reports_expired(
    channel, channel_module, fake_client, approval_service, monkeypatch,
):
    """引擎自己等到超时时也要补一帧结论。

    wait_for_approval 超时是在 ApprovalService 内部直接 resolve(TIMEOUT)，
    不经过 handle_approval_decision，平台因此永远收不到 approval.resolved，
    工作台只能靠本地倒计时猜卡片是否作废。
    """
    monkeypatch.setattr(channel_module, "_APPROVAL_EXPIRY_GRACE_S", 0.01)
    approval_service.pending["ap-1"] = _pending()
    approval_service.pending["ap-1"].timeout_seconds = 0.01

    async def scenario():
        await channel.send_approval_notification(
            session_id="s", user_id="u", request_id="ap-1", tool_name="Bash",
            severity="INFO", result_summary="risk",
            channel_meta={"request_id": "req-1", "trace_id": "tr-1"},
        )
        await asyncio.sleep(0.1)

    _run(scenario())

    assert fake_client.approvals[-1] == {
        "reply_to": "req-1", "trace_id": "tr-1",
        "request_id": "ap-1", "status": "expired",
    }
    assert "ap-1" not in channel._approval_reply
    assert "ap-1" not in channel._approval_watchdogs


def test_platform_decision_cancels_expiry_watchdog(
    channel, channel_module, fake_client, approval_service, monkeypatch,
):
    """用户按时点了决策，守护任务必须撤掉，不能再补一帧 expired 覆盖结论。"""
    monkeypatch.setattr(channel_module, "_APPROVAL_EXPIRY_GRACE_S", 0.01)
    approval_service.pending["ap-1"] = _pending()
    approval_service.pending["ap-1"].timeout_seconds = 0.01

    async def scenario():
        await channel.send_approval_notification(
            session_id="s", user_id="u", request_id="ap-1", tool_name="Bash",
            severity="INFO", result_summary="risk",
            channel_meta={"request_id": "req-1", "trace_id": "tr-1"},
        )
        await channel.handle_approval_decision({
            "request_id": "ap-1", "decision": "approve", "scope": "exact",
        })
        await asyncio.sleep(0.1)

    _run(scenario())

    assert fake_client.approvals[-1]["status"] == "approved"
    assert "ap-1" not in channel._approval_watchdogs


# ── tunnel client ────────────────────────────────────────────────────


def test_derive_tunnel_url(tunnel_module):
    assert (
        tunnel_module._derive_tunnel_url("http://localhost:4510/api/v1")
        == "ws://localhost:4510/api/v1/tunnel/connect"
    )
    assert (
        tunnel_module._derive_tunnel_url("https://example.test/api/v1/")
        == "wss://example.test/api/v1/tunnel/connect"
    )


def test_tunnel_client_dispatches_approval_decision(tunnel_module):
    seen = []

    async def handler(payload):
        seen.append(payload)

    client = tunnel_module.TunnelClient(on_approval_decision=handler)

    async def drive():
        await client._handle_message({
            "type": "approval.decision",
            "payload": {"request_id": "ap-1", "decision": "approve"},
        })
        await asyncio.sleep(0)

    _run(drive())
    assert seen == [{"request_id": "ap-1", "decision": "approve"}]


def test_tunnel_client_forwards_session_id(tunnel_module):
    seen = []

    async def handler(
        request_id, trace_id, messages, workspace_id, no_reply, session_key,
        approval_level,
    ):
        seen.append((request_id, workspace_id, no_reply, session_key))

    client = tunnel_module.TunnelClient(on_chat_request=handler)

    async def drive():
        await client._handle_message({
            "type": "chat.request",
            "id": "req-1",
            "traceId": "tr-1",
            "payload": {
                "messages": [{"role": "user", "content": "hi"}],
                "workspace_id": "ws-1",
                "session_id": "sess-9",
            },
        })
        await asyncio.sleep(0)

    _run(drive())
    assert seen == [("req-1", "ws-1", False, "sess-9")]


def test_tunnel_client_forwards_approval_level(tunnel_module):
    """审批档位从 tunnel 帧一路透传给 channel handler；缺省为空串。"""
    seen = []

    async def handler(
        request_id, trace_id, messages, workspace_id, no_reply, session_key,
        approval_level,
    ):
        seen.append(approval_level)

    client = tunnel_module.TunnelClient(on_chat_request=handler)

    async def drive():
        for payload in (
            {"messages": [], "workspace_id": "ws-1", "approval_level": "off"},
            {"messages": [], "workspace_id": "ws-1"},
        ):
            await client._handle_message({
                "type": "chat.request", "id": "req-1", "payload": payload,
            })
            await asyncio.sleep(0)

    _run(drive())
    assert seen == ["off", ""]


def test_tunnel_client_session_id_optional(tunnel_module):
    """老后端不带 session_id 时回落到 workspace 级 key，不能报错。"""
    seen = []

    async def handler(
        request_id, trace_id, messages, workspace_id, no_reply, session_key,
        approval_level,
    ):
        seen.append(session_key)

    client = tunnel_module.TunnelClient(on_chat_request=handler)

    async def drive():
        await client._handle_message({
            "type": "chat.request",
            "id": "req-1",
            "payload": {"messages": [], "workspace_id": "ws-1"},
        })
        await asyncio.sleep(0)

    _run(drive())
    assert seen == [""]


def test_tunnel_client_reads_env(monkeypatch, tunnel_module):
    monkeypatch.setenv("STAFFOS_API_URL", "http://backend:4510/api/v1")
    monkeypatch.setenv("STAFFOS_INSTANCE_ID", "inst-1")
    monkeypatch.setenv("STAFFOS_TOKEN", "secret")
    monkeypatch.delenv("STAFFOS_TUNNEL_URL", raising=False)

    client = tunnel_module.TunnelClient()
    assert client.instance_id == "inst-1"
    assert client._url == "ws://backend:4510/api/v1/tunnel/connect"
    assert client._token == "secret"
