"""清空 dataagent 会话时的磁盘清理。

重点在**删了什么、没删什么**：会话独占的工作目录要删干净，别的会话、别的
workspace、以及平台不认识的目录一个都不能碰。
"""

import json

import pytest

from app.services.dataagent_session import (
    _workspace_subdir_rel,
    clear_workspace_session,
)

_STORE = ".data-agent/adapter-sessions.json"
_WS = ".data-agent/workspace"


class FakeFS:
    """够用的 RemoteFS 替身：文件按路径存，目录只记被删过什么。"""

    def __init__(self, files: dict[str, str] | None = None,
                 dirs: dict[str, list[dict]] | None = None):
        self.files = files or {}
        self.dirs = dirs or {}
        self.removed: list[str] = []

    async def read_text(self, path: str):
        return self.files.get(path)

    async def write_text(self, path: str, content: str) -> None:
        self.files[path] = content

    async def list_dir(self, path: str):
        return self.dirs.get(path)

    async def remove(self, path: str) -> None:
        self.removed.append(path)
        self.files.pop(path, None)


def _binding(session_id: str, key: str) -> dict:
    return {"sessionId": session_id, "workDir": f"/root/{_WS}/{key}"}


def _store(entries: dict) -> dict[str, str]:
    return {_STORE: json.dumps(entries)}


@pytest.mark.asyncio
async def test_clears_work_dir_of_matching_sessions_only():
    fs = FakeFS(_store({
        "workspace:ws-1": _binding("s1", "ws-1"),
        "workspace:ws-1:conv-a": _binding("s2", "conv-a"),
        "workspace:ws-2:conv-b": _binding("s3", "conv-b"),
    }))

    assert await clear_workspace_session(fs, "ws-1") is True

    assert sorted(fs.removed) == [f"{_WS}/conv-a", f"{_WS}/ws-1"]
    # 绑定只留下别的 workspace 的那条。
    assert list(json.loads(fs.files[_STORE])) == ["workspace:ws-2:conv-b"]


@pytest.mark.asyncio
async def test_removes_transcript_and_work_dir_together():
    fs = FakeFS(
        _store({"workspace:ws-1:conv-a": _binding("sess-a", "conv-a")}),
        dirs={".data-agent/projects": [{"name": "-root-x", "is_dir": True}],
              ".data-agent/projects/-root-x": [
                  {"name": "sess-a.jsonl"}, {"name": "other.jsonl"},
              ]},
    )

    await clear_workspace_session(fs, "ws-1")

    assert ".data-agent/projects/-root-x/sess-a.jsonl" in fs.removed
    assert ".data-agent/projects/-root-x/other.jsonl" not in fs.removed
    assert f"{_WS}/conv-a" in fs.removed


@pytest.mark.asyncio
async def test_work_dir_removal_failure_does_not_abort_clear():
    """磁盘清理失败不该把断上下文这件主线事也带崩。"""
    class Boom(FakeFS):
        async def remove(self, path: str) -> None:
            raise OSError("device busy")

    fs = Boom(_store({"workspace:ws-1": _binding("s1", "ws-1")}))

    assert await clear_workspace_session(fs, "ws-1") is True
    assert list(json.loads(fs.files[_STORE])) == []


@pytest.mark.asyncio
async def test_no_matching_binding_is_a_noop():
    fs = FakeFS(_store({"workspace:ws-2": _binding("s1", "ws-2")}))

    assert await clear_workspace_session(fs, "ws-1") is False
    assert fs.removed == []


@pytest.mark.asyncio
async def test_binding_without_work_dir_still_clears():
    """老版本 bridge 写的绑定可能没有 workDir，不能因此整条跳过。"""
    fs = FakeFS(_store({"workspace:ws-1": {"sessionId": "s1"}}))

    assert await clear_workspace_session(fs, "ws-1") is True
    assert fs.removed == []


@pytest.mark.parametrize("work_dir, expected", [
    (f"/root/{_WS}/conv-a", f"{_WS}/conv-a"),
    (f"{_WS}/conv-a", f"{_WS}/conv-a"),
    (f"/root/{_WS}/conv-a/", f"{_WS}/conv-a"),
    # 根目录本身是所有会话共用的。
    (f"/root/{_WS}", None),
    (f"/root/{_WS}/", None),
    # 平台不认识的目录：DATA_AGENT_DEFAULT_WORKSPACE 被改到别处。
    ("/root/somewhere/else", None),
    ("/data/shared", None),
    # 绕出去的路径。
    (f"/root/{_WS}/../projects", None),
    # 目录名恰好以 workspace 开头，但不是它的子目录。
    (f"/root/{_WS}-backup/conv-a", None),
])
def test_workspace_subdir_rel(work_dir, expected):
    assert _workspace_subdir_rel(work_dir) == expected
