"""对话内任务识别的信封提取测试。

这是整条链路里最脆弱的一环：工具结果的形态由引擎与桥接层决定，openclaw 给
结构化对象、qwenpaw 给 JSON 字符串、Bash 调脚本给夹着日志的 stdout。任何一种
形态识别不出，对话里的任务卡片就会静默消失，且没有任何报错。
"""

from __future__ import annotations

import json

from app.services.session_tasks import ENVELOPE_KEY, extract_task_envelope

_TASK = {
    "id": "task-1", "seq": 3, "title": "写方案",
    "status": "in_progress", "priority": "high",
    "assignee_instance_id": "inst-1",
}
_ENVELOPE = {"kind": "updated", "task": _TASK, "changed": ["status"]}
_RESPONSE = {"code": 0, "message": "success", "data": _TASK, ENVELOPE_KEY: _ENVELOPE}


class TestFormats:
    """三种工具结果形态都要能识别。"""

    def test_dict_result(self):
        # openclaw 链路：结果已是结构化对象
        assert extract_task_envelope(_RESPONSE) == _ENVELOPE

    def test_json_string_result(self):
        # qwenpaw/hermes 链路：桥接层序列化过一次
        assert extract_task_envelope(json.dumps(_RESPONSE)) == _ENVELOPE

    def test_stdout_with_surrounding_noise(self):
        # Bash 调脚本：stdout 里 JSON 前后夹着日志行
        text = f"INFO calling api\n{json.dumps(_RESPONSE)}\ndone in 0.2s"
        assert extract_task_envelope(text) == _ENVELOPE

    def test_mcp_content_block_list(self):
        blocks = [{"type": "text"}, json.dumps(_RESPONSE)]
        assert extract_task_envelope(blocks) == _ENVELOPE


class TestNonMatches:
    """识别不出必须安静地返回 None，绝不抛异常打断对话流。"""

    def test_plain_tool_result(self):
        assert extract_task_envelope({"code": 0, "data": {"x": 1}}) is None

    def test_unrelated_text(self):
        assert extract_task_envelope("总共 3 个文件已写入") is None

    def test_malformed_json(self):
        assert extract_task_envelope('{"_task_event": {broken') is None

    def test_none_and_scalars(self):
        for value in (None, 42, True, b"bytes"):
            assert extract_task_envelope(value) is None

    def test_truncated_envelope(self):
        # 工具结果超长被截断，信封只剩半截
        truncated = json.dumps(_RESPONSE)[:60]
        assert extract_task_envelope(truncated) is None


class TestShapeValidation:
    """形状不对的信封一律拒绝，避免半成品进入事件流。"""

    def test_unknown_kind(self):
        bad = {ENVELOPE_KEY: {"kind": "deleted", "task": _TASK}}
        assert extract_task_envelope(bad) is None

    def test_task_without_id(self):
        bad = {ENVELOPE_KEY: {"kind": "created", "task": {"title": "无 id"}}}
        assert extract_task_envelope(bad) is None

    def test_task_not_a_dict(self):
        bad = {ENVELOPE_KEY: {"kind": "created", "task": "task-1"}}
        assert extract_task_envelope(bad) is None

    def test_envelope_not_a_dict(self):
        assert extract_task_envelope({ENVELOPE_KEY: "created"}) is None


def test_created_envelope_roundtrip():
    """create_task 的信封（changed 为空）同样识别。"""
    env = {"kind": "created", "task": _TASK, "changed": []}
    result = extract_task_envelope({"code": 0, ENVELOPE_KEY: env})
    assert result is not None
    assert result["kind"] == "created"
    assert result["task"]["id"] == "task-1"
