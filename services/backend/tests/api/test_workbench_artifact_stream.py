"""Workbench chat 流集成测试：run 结束快照 diff -> artifact.created 事件。

qwenpaw/hermes 链路没有工具级写文件检测，产物全靠 run 前后的会话目录快照
diff 兜底。这里 mock tunnel 与 remote_fs，验证 shell 等任意方式生成的文件在
DONE 后以 artifact.created 事件下发，且 URL 指向会话文件下载端点。
"""
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
from httpx import AsyncClient


class _SnapshotFS:
    """pre 快照时会话目录不存在，post 快照时返回本轮生成的文件。"""

    def __init__(self) -> None:
        self.calls = 0

    async def list_dir(self, path: str):
        self.calls += 1
        if self.calls == 1:
            return None  # pre：目录尚未创建
        return [
            {"name": "report.docx", "is_dir": False, "size": 41000, "modified_at": 99.0},
        ]


@pytest.mark.asyncio
async def test_chat_stream_emits_artifact_for_new_session_file(
    portal_client: AsyncClient, workbench_session_fixture,
):
    from app.services import nfs_mount
    from app.services.tunnel import tunnel_adapter
    from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType

    async def tunnel_stream():
        yield TunnelMessage(
            type=TunnelMessageType.CHAT_RESPONSE_CHUNK,
            payload={"content": "文档已生成。"},
        )
        yield TunnelMessage(
            type=TunnelMessageType.CHAT_RESPONSE_DONE, payload={},
        )

    async def fake_send_chat_request(*args, **kwargs):
        return tunnel_stream()

    fs = _SnapshotFS()

    @asynccontextmanager
    async def fake_remote_fs(instance, db):
        yield fs

    with patch.object(tunnel_adapter, "send_chat_request",
                      side_effect=fake_send_chat_request), \
         patch.object(type(tunnel_adapter), "connected_instances",
                      property(lambda self: {workbench_session_fixture.instance_id})), \
         patch.object(nfs_mount, "remote_fs", fake_remote_fs):

        resp = await portal_client.post(
            f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
            json={"message": "生成一份报告"},
        )

    assert resp.status_code == 200
    assert fs.calls == 2  # pre + post 各一次
    assert '"artifact.created"' in resp.text
    assert "report.docx" in resp.text
    assert "/workbench/files/download?session_id=" in resp.text
    assert '"run.completed"' in resp.text


@pytest.mark.asyncio
async def test_chat_stream_mentioned_file_wins_over_intermediates(
    portal_client: AsyncClient, workbench_session_fixture,
):
    """还原生产场景：npm 依赖 + 生成脚本 + 报告同轮产生，回复提到报告文件名
    时只登记报告——中间文件不淹没下载区。"""
    from app.services import nfs_mount
    from app.services.tunnel import tunnel_adapter
    from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType

    async def tunnel_stream():
        yield TunnelMessage(
            type=TunnelMessageType.CHAT_RESPONSE_CHUNK,
            payload={"content": "Word 文档已生成：广昌达营业额报告.docx"},
        )
        yield TunnelMessage(
            type=TunnelMessageType.CHAT_RESPONSE_DONE, payload={},
        )

    async def fake_send_chat_request(*args, **kwargs):
        return tunnel_stream()

    class _FS:
        def __init__(self) -> None:
            self.snapshot_round = 0
            self.listed: list[str] = []

        async def list_dir(self, path: str):
            self.listed.append(path)
            if path.endswith("node_modules"):
                return [
                    {"name": "pako.js", "is_dir": False, "size": 9, "modified_at": 2.0},
                ]
            # 会话根：pre 时不存在，post 时含脚本、依赖目录与报告。
            self.snapshot_round += 1
            if self.snapshot_round == 1:
                return None
            return [
                {"name": "gen.js", "is_dir": False, "size": 11000, "modified_at": 1.0},
                {"name": "node_modules", "is_dir": True, "size": 0, "modified_at": 1.0},
                {"name": "广昌达营业额报告.docx", "is_dir": False, "size": 41000,
                 "modified_at": 3.0},
            ]

    fs = _FS()

    @asynccontextmanager
    async def fake_remote_fs(instance, db):
        yield fs

    with patch.object(tunnel_adapter, "send_chat_request",
                      side_effect=fake_send_chat_request), \
         patch.object(type(tunnel_adapter), "connected_instances",
                      property(lambda self: {workbench_session_fixture.instance_id})), \
         patch.object(nfs_mount, "remote_fs", fake_remote_fs):

        resp = await portal_client.post(
            f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
            json={"message": "生成营业额报告"},
        )

    assert resp.status_code == 200
    assert resp.text.count('"artifact.created"') == 1
    assert "广昌达营业额报告.docx" in resp.text
    assert "gen.js" not in resp.text.split('"artifact.created"')[1]
    # 依赖目录未被扫描。
    assert not any(p.endswith("node_modules") for p in fs.listed)


@pytest.mark.asyncio
async def test_chat_stream_send_file_tool_emits_artifact_once(
    portal_client: AsyncClient, workbench_session_fixture,
):
    """send_file_to_user 成功即实时登记产物；快照 diff 对同一路径去重不重发。"""
    from app.services import nfs_mount
    from app.services.tunnel import tunnel_adapter
    from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType

    async def tunnel_stream():
        yield TunnelMessage(
            type=TunnelMessageType.CHAT_RESPONSE_TOOL,
            payload={
                "call_id": "c1", "name": "send_file_to_user",
                "arguments": '{"file_path": "报告.docx"}',
            },
        )
        yield TunnelMessage(
            type=TunnelMessageType.CHAT_RESPONSE_TOOL_RESULT,
            payload={"call_id": "c1", "ok": True, "result": "File sent successfully."},
        )
        yield TunnelMessage(
            type=TunnelMessageType.CHAT_RESPONSE_CHUNK,
            payload={"content": "文档已发送给你"},
        )
        yield TunnelMessage(
            type=TunnelMessageType.CHAT_RESPONSE_DONE, payload={},
        )

    async def fake_send_chat_request(*args, **kwargs):
        return tunnel_stream()

    class _FS:
        """pre 时目录不存在；post 时快照里也有同一份文件（验证去重）。"""

        def __init__(self) -> None:
            self.calls = 0

        async def list_dir(self, path: str):
            self.calls += 1
            if self.calls == 1:
                return None
            return [
                {"name": "报告.docx", "is_dir": False, "size": 41000, "modified_at": 9.0},
            ]

    @asynccontextmanager
    async def fake_remote_fs(instance, db):
        yield _FS()

    with patch.object(tunnel_adapter, "send_chat_request",
                      side_effect=fake_send_chat_request), \
         patch.object(type(tunnel_adapter), "connected_instances",
                      property(lambda self: {workbench_session_fixture.instance_id})), \
         patch.object(nfs_mount, "remote_fs", fake_remote_fs):

        resp = await portal_client.post(
            f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
            json={"message": "把报告发我"},
        )

    assert resp.status_code == 200
    assert resp.text.count('"artifact.created"') == 1
    # 实时性：产物事件先于正文与 run.completed 出现。
    assert resp.text.index('"artifact.created"') < resp.text.index('"run.completed"')
    assert "/workbench/files/download?session_id=" in resp.text


@pytest.mark.asyncio
async def test_chat_stream_send_file_error_no_artifact(
    portal_client: AsyncClient, workbench_session_fixture,
):
    """send_file_to_user 输出 Error 文本（QwenPaw 失败约定）时不登记产物。"""
    from app.services import nfs_mount
    from app.services.tunnel import tunnel_adapter
    from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType

    async def tunnel_stream():
        yield TunnelMessage(
            type=TunnelMessageType.CHAT_RESPONSE_TOOL,
            payload={
                "call_id": "c1", "name": "send_file_to_user",
                "arguments": '{"file_path": "missing.docx"}',
            },
        )
        yield TunnelMessage(
            type=TunnelMessageType.CHAT_RESPONSE_TOOL_RESULT,
            payload={
                "call_id": "c1", "ok": True,
                "result": "Error: The file missing.docx does not exist.",
            },
        )
        yield TunnelMessage(
            type=TunnelMessageType.CHAT_RESPONSE_DONE, payload={},
        )

    async def fake_send_chat_request(*args, **kwargs):
        return tunnel_stream()

    class _EmptyFS:
        async def list_dir(self, path: str):
            return None

    @asynccontextmanager
    async def fake_remote_fs(instance, db):
        yield _EmptyFS()

    with patch.object(tunnel_adapter, "send_chat_request",
                      side_effect=fake_send_chat_request), \
         patch.object(type(tunnel_adapter), "connected_instances",
                      property(lambda self: {workbench_session_fixture.instance_id})), \
         patch.object(nfs_mount, "remote_fs", fake_remote_fs):

        resp = await portal_client.post(
            f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
            json={"message": "发个不存在的文件"},
        )

    assert resp.status_code == 200
    assert '"artifact.created"' not in resp.text


@pytest.mark.asyncio
async def test_chat_stream_no_artifact_when_no_new_files(
    portal_client: AsyncClient, workbench_session_fixture,
):
    """前后快照一致（本轮未产出文件）时不发 artifact.created。"""
    from app.services import nfs_mount
    from app.services.tunnel import tunnel_adapter
    from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType

    async def tunnel_stream():
        yield TunnelMessage(
            type=TunnelMessageType.CHAT_RESPONSE_CHUNK, payload={"content": "好的"},
        )
        yield TunnelMessage(
            type=TunnelMessageType.CHAT_RESPONSE_DONE, payload={},
        )

    async def fake_send_chat_request(*args, **kwargs):
        return tunnel_stream()

    class _StableFS:
        async def list_dir(self, path: str):
            return [
                {"name": "old.md", "is_dir": False, "size": 3, "modified_at": 1.0},
            ]

    @asynccontextmanager
    async def fake_remote_fs(instance, db):
        yield _StableFS()

    with patch.object(tunnel_adapter, "send_chat_request",
                      side_effect=fake_send_chat_request), \
         patch.object(type(tunnel_adapter), "connected_instances",
                      property(lambda self: {workbench_session_fixture.instance_id})), \
         patch.object(nfs_mount, "remote_fs", fake_remote_fs):

        resp = await portal_client.post(
            f"/api/v1/workbench/sessions/{workbench_session_fixture.id}/chat",
            json={"message": "你好"},
        )

    assert resp.status_code == 200
    assert '"artifact.created"' not in resp.text
    assert '"run.completed"' in resp.text
