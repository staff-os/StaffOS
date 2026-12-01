"""AgentOS 对话写文件 -> 产物路径归一化与产物构造的单元测试。"""

import pytest

from app.api.portal import workbench
from app.core.exceptions import ForbiddenError

SESSION_ID = "sess-abc-123"


def test_extract_file_path_arg_prefers_key_order() -> None:
    assert workbench._extract_file_path_arg({"file_path": " a.md "}) == "a.md"
    assert workbench._extract_file_path_arg({"path": "b.md"}) == "b.md"
    assert workbench._extract_file_path_arg({"file_path": "x", "path": "y"}) == "x"
    assert workbench._extract_file_path_arg({"nope": 1}) is None
    assert workbench._extract_file_path_arg({"file_path": "   "}) is None


def test_normalize_sandbox_relpath_strips_pod_home() -> None:
    assert (
        workbench._normalize_sandbox_relpath(
            "/root/.openclaw/workspace/report.md", SESSION_ID,
        )
        == f".openclaw/workspace/{SESSION_ID}/report.md"
    )


def test_normalize_sandbox_relpath_resolves_relative_to_workspace() -> None:
    assert (
        workbench._normalize_sandbox_relpath("report.md", SESSION_ID)
        == f".openclaw/workspace/{SESSION_ID}/report.md"
    )
    assert (
        workbench._normalize_sandbox_relpath("docs/a/b.txt", SESSION_ID)
        == f".openclaw/workspace/{SESSION_ID}/docs/a/b.txt"
    )


def test_normalize_sandbox_relpath_handles_absolute_paths() -> None:
    assert (
        workbench._normalize_sandbox_relpath("/root/foo.md", SESSION_ID)
        == f".openclaw/workspace/{SESSION_ID}/foo.md"
    )
    assert (
        workbench._normalize_sandbox_relpath("/tmp/x.txt", SESSION_ID)
        == f".openclaw/workspace/{SESSION_ID}/tmp/x.txt"
    )


def test_normalize_sandbox_relpath_rejects_traversal_and_empty() -> None:
    assert workbench._normalize_sandbox_relpath("../../etc/passwd", SESSION_ID) is None
    assert workbench._normalize_sandbox_relpath("/root/.openclaw/../secret", SESSION_ID) is None
    assert workbench._normalize_sandbox_relpath("", SESSION_ID) is None
    assert workbench._normalize_sandbox_relpath("/root", SESSION_ID) is None
    assert workbench._normalize_sandbox_relpath(".openclaw/workspace", SESSION_ID) is None


def test_normalize_sandbox_relpath_dedups_existing_session_prefix() -> None:
    # agent 已按系统提示写入会话子目录时不再双重嵌套
    assert (
        workbench._normalize_sandbox_relpath(
            f"/root/.openclaw/workspace/{SESSION_ID}/report.md", SESSION_ID,
        )
        == f".openclaw/workspace/{SESSION_ID}/report.md"
    )
    assert (
        workbench._normalize_sandbox_relpath(
            f".openclaw/workspace/{SESSION_ID}/docs/a.txt", SESSION_ID,
        )
        == f".openclaw/workspace/{SESSION_ID}/docs/a.txt"
    )
    # 碰巧与 session_id 同名但无后续段的文件不受影响
    assert (
        workbench._normalize_sandbox_relpath(SESSION_ID, SESSION_ID)
        == f".openclaw/workspace/{SESSION_ID}/{SESSION_ID}"
    )


def test_normalize_sandbox_relpath_rejects_invalid_session_id() -> None:
    # session_id 含路径分隔符或穿越段时拒绝
    assert workbench._normalize_sandbox_relpath("x.md", "") is None
    assert workbench._normalize_sandbox_relpath("x.md", "sess/../../etc") is None
    assert workbench._normalize_sandbox_relpath("x.md", "sess..id") is None


def test_build_file_artifact_carries_download_url() -> None:
    rel_path = f".openclaw/workspace/{SESSION_ID}/a b.md"
    art = workbench._build_file_artifact(SESSION_ID, rel_path, 42)
    assert art.kind.value == "file"
    assert art.name == "a b.md"
    assert art.size == 42
    assert art.metadata == {"path": rel_path}
    # session_id 与 path 都需 url-encode（空格/点等）。
    assert art.url == (
        f"/workbench/files/download?session_id={SESSION_ID}"
        "&path=.openclaw%2Fworkspace%2Fsess-abc-123%2Fa%20b.md"
    )


def test_build_file_artifact_with_instance_id() -> None:
    """任务会话不绑实例，产物必须自带 instance_id 才能定位到沙箱。"""
    rel_path = f".openclaw/workspace/{SESSION_ID}/report.pdf"
    art = workbench._build_file_artifact(
        SESSION_ID, rel_path, 7, instance_id="inst-1",
    )
    # id 带上实例，避免多位员工写同名文件时在 run.artifacts 里互相覆盖。
    assert art.id == f"file:inst-1:{rel_path}"
    assert art.metadata == {"path": rel_path, "instance_id": "inst-1"}
    assert art.url.endswith("&instance_id=inst-1")


def test_build_file_artifact_without_instance_id_unchanged() -> None:
    """单聊路径不传 instance_id，id 与 URL 形态必须与历史产物一致（回放不受影响）。"""
    rel_path = f".openclaw/workspace/{SESSION_ID}/report.pdf"
    art = workbench._build_file_artifact(SESSION_ID, rel_path, 7)
    assert art.id == f"file:{rel_path}"
    assert "instance_id" not in art.url
    assert "instance_id" not in art.metadata


# ── 共享文件产物 ─────────────────────────────────────────


def _shared_upload_result(data: dict) -> dict:
    """模拟 channel jsonResult 包装的 upload_file 工具结果。"""
    import json

    payload = {"code": 0, "data": data}
    return {
        "content": [{"type": "text", "text": json.dumps(payload)}],
        "details": payload,
    }


_FILE_INFO = {
    "id": "f-123",
    "name": "报告.docx",
    "is_directory": False,
    "file_size": 41000,
    "parent_path": "/documents",
}


def test_extract_shared_file_info_from_details() -> None:
    info = workbench._extract_shared_file_info(_shared_upload_result(_FILE_INFO))
    assert info == {"id": "f-123", "name": "报告.docx", "size": 41000}


def test_extract_shared_file_info_from_content_text_only() -> None:
    import json

    result = {"content": [{"type": "text", "text": json.dumps({"code": 0, "data": _FILE_INFO})}]}
    info = workbench._extract_shared_file_info(result)
    assert info == {"id": "f-123", "name": "报告.docx", "size": 41000}


def test_extract_shared_file_info_rejects_bad_shapes() -> None:
    assert workbench._extract_shared_file_info(None) is None
    assert workbench._extract_shared_file_info("not json") is None
    assert workbench._extract_shared_file_info({"details": {"error": True}}) is None
    # 目录节点不登记为产物
    dir_info = {**_FILE_INFO, "is_directory": True}
    assert workbench._extract_shared_file_info(_shared_upload_result(dir_info)) is None


def test_build_shared_file_artifact_carries_download_url() -> None:
    art = workbench._build_shared_file_artifact(
        SESSION_ID, {"id": "f-123", "name": "报告.docx", "size": 41000},
    )
    assert art.id == "shared:f-123"
    assert art.kind.value == "file"
    assert art.name == "报告.docx"
    assert art.size == 41000
    assert art.url == (
        f"/workbench/shared-files/download?session_id={SESSION_ID}&file_id=f-123"
    )


# ── _resolve_session_path ───────────────────────────────


def test_resolve_session_path_empty_returns_session_root() -> None:
    assert (
        workbench._resolve_session_path(SESSION_ID, "")
        == f".openclaw/workspace/{SESSION_ID}"
    )
    assert (
        workbench._resolve_session_path(SESSION_ID, "  ")
        == f".openclaw/workspace/{SESSION_ID}"
    )


def test_resolve_session_path_relative_path_is_namespaced() -> None:
    assert (
        workbench._resolve_session_path(SESSION_ID, "report.md")
        == f".openclaw/workspace/{SESSION_ID}/report.md"
    )
    assert (
        workbench._resolve_session_path(SESSION_ID, "sub/a.txt")
        == f".openclaw/workspace/{SESSION_ID}/sub/a.txt"
    )


def test_resolve_session_path_already_in_session_root_passes_through() -> None:
    full = f".openclaw/workspace/{SESSION_ID}/report.md"
    assert workbench._resolve_session_path(SESSION_ID, full) == full
    root = f".openclaw/workspace/{SESSION_ID}"
    assert workbench._resolve_session_path(SESSION_ID, root) == root


def test_resolve_session_path_other_session_prefix_is_forbidden() -> None:
    other = ".openclaw/workspace/other-session/report.md"
    with pytest.raises(ForbiddenError):
        workbench._resolve_session_path(SESSION_ID, other)


def test_resolve_session_path_workspace_root_is_forbidden() -> None:
    with pytest.raises(ForbiddenError):
        workbench._resolve_session_path(SESSION_ID, ".openclaw/workspace")
    with pytest.raises(ForbiddenError):
        workbench._resolve_session_path(SESSION_ID, ".openclaw")


def test_resolve_session_path_allows_canvas_subtree() -> None:
    assert (
        workbench._resolve_session_path(SESSION_ID, ".openclaw/canvas")
        == ".openclaw/canvas"
    )
    assert (
        workbench._resolve_session_path(SESSION_ID, ".openclaw/canvas/chart.png")
        == ".openclaw/canvas/chart.png"
    )
    with pytest.raises(ForbiddenError):
        workbench._resolve_session_path(SESSION_ID, ".openclaw/canvas/../secret")


def test_resolve_session_path_traversal_is_forbidden() -> None:
    with pytest.raises(ForbiddenError):
        workbench._resolve_session_path(
            SESSION_ID, f".openclaw/workspace/{SESSION_ID}/../other/x.md",
        )


def test_resolve_session_path_invalid_session_id_is_forbidden() -> None:
    with pytest.raises(ForbiddenError):
        workbench._resolve_session_path("sess/../id", "x.md")
    with pytest.raises(ForbiddenError):
        workbench._resolve_session_path("", "x.md")


# ── runtime-aware workspace path ─────────────────────────


def test_workspace_rel_for_runtime() -> None:
    assert workbench._workspace_rel_for_runtime("openclaw") == ".openclaw/workspace"
    assert workbench._workspace_rel_for_runtime("hermes") == ".hermes/workspace"
    # qwenpaw 的 agent 工作区是 per-agent 子目录，会话目录必须挂在它下面，
    # 否则引擎治理策略的 WORKSPACE_DIR 放行规则命中不了，读写都要人工审批。
    assert (
        workbench._workspace_rel_for_runtime("qwenpaw")
        == ".qwenpaw/workspaces/default/workspace"
    )
    # None / 未知 runtime 回退到 openclaw 默认值
    assert workbench._workspace_rel_for_runtime(None) == ".openclaw/workspace"
    assert workbench._workspace_rel_for_runtime("unknown") == ".openclaw/workspace"


def test_canvas_rel_for_runtime() -> None:
    assert workbench._canvas_rel_for_runtime("openclaw") == ".openclaw/canvas"
    assert workbench._canvas_rel_for_runtime(None) == ".openclaw/canvas"
    assert workbench._canvas_rel_for_runtime("qwenpaw") is None
    assert workbench._canvas_rel_for_runtime("hermes") is None


def test_normalize_sandbox_relpath_qwenpaw() -> None:
    ws = ".qwenpaw/workspace"
    # 相对路径
    assert (
        workbench._normalize_sandbox_relpath("report.md", SESSION_ID, ws)
        == f".qwenpaw/workspace/{SESSION_ID}/report.md"
    )
    # /root/ 绝对路径
    assert (
        workbench._normalize_sandbox_relpath("/root/.qwenpaw/workspace/report.md", SESSION_ID, ws)
        == f".qwenpaw/workspace/{SESSION_ID}/report.md"
    )
    # agent 已带 session 子目录
    assert (
        workbench._normalize_sandbox_relpath(
            f"/root/.qwenpaw/workspace/{SESSION_ID}/docs/a.txt", SESSION_ID, ws,
        )
        == f".qwenpaw/workspace/{SESSION_ID}/docs/a.txt"
    )
    # 空路径 / 非法路径
    assert workbench._normalize_sandbox_relpath("", SESSION_ID, ws) is None
    assert workbench._normalize_sandbox_relpath("..", SESSION_ID, ws) is None


def test_normalize_sandbox_relpath_hermes() -> None:
    ws = ".hermes/workspace"
    assert (
        workbench._normalize_sandbox_relpath("output.json", SESSION_ID, ws)
        == f".hermes/workspace/{SESSION_ID}/output.json"
    )
    assert (
        workbench._normalize_sandbox_relpath("/root/result.txt", SESSION_ID, ws)
        == f".hermes/workspace/{SESSION_ID}/result.txt"
    )


def test_resolve_session_path_qwenpaw() -> None:
    ws = ".qwenpaw/workspace"
    cv = None  # qwenpaw 无 canvas
    # 空 path -> session root
    assert (
        workbench._resolve_session_path(SESSION_ID, "", ws, cv)
        == f".qwenpaw/workspace/{SESSION_ID}"
    )
    # 相对路径
    assert (
        workbench._resolve_session_path(SESSION_ID, "report.md", ws, cv)
        == f".qwenpaw/workspace/{SESSION_ID}/report.md"
    )
    # 已含 session 前缀
    full = f".qwenpaw/workspace/{SESSION_ID}/report.md"
    assert workbench._resolve_session_path(SESSION_ID, full, ws, cv) == full
    # 其他 session 越权
    with pytest.raises(ForbiddenError):
        workbench._resolve_session_path(SESSION_ID, ".qwenpaw/workspace/other/report.md", ws, cv)
    # canvas 路径在不支持 canvas 的引擎上被拒绝
    with pytest.raises(ForbiddenError):
        workbench._resolve_session_path(SESSION_ID, ".openclaw/canvas/chart.png", ws, cv)


def test_resolve_session_path_hermes() -> None:
    ws = ".hermes/workspace"
    cv = None  # hermes 无 canvas
    assert (
        workbench._resolve_session_path(SESSION_ID, "", ws, cv)
        == f".hermes/workspace/{SESSION_ID}"
    )
    assert (
        workbench._resolve_session_path(SESSION_ID, "data.csv", ws, cv)
        == f".hermes/workspace/{SESSION_ID}/data.csv"
    )
    # canvas 路径被拒绝
    with pytest.raises(ForbiddenError):
        workbench._resolve_session_path(SESSION_ID, ".openclaw/canvas", ws, cv)


def test_resolve_session_path_default_params_match_openclaw() -> None:
    """不传 workspace_rel/canvas_rel 时行为与 openclaw 一致（向后兼容）。"""
    assert (
        workbench._resolve_session_path(SESSION_ID, "")
        == f".openclaw/workspace/{SESSION_ID}"
    )
    assert (
        workbench._resolve_session_path(SESSION_ID, ".openclaw/canvas/chart.png")
        == ".openclaw/canvas/chart.png"
    )


# ── run 产物快照兜底 ─────────────────────────────────────


def test_diff_snapshot_detects_new_and_modified() -> None:
    pre = {"a.md": (1.0, 10), "b.md": (1.0, 20)}
    post = {
        "a.md": (1.0, 10),  # 未变
        "b.md": (2.0, 25),  # 变化
        "c.docx": (3.0, 30),  # 新增
    }
    assert workbench._diff_snapshot(pre, post) == [("b.md", 25, 2.0), ("c.docx", 30, 3.0)]


def test_diff_snapshot_ignores_deleted_and_unchanged() -> None:
    pre = {"tmp.py": (1.0, 5), "keep.md": (1.0, 9)}
    post = {"keep.md": (1.0, 9)}
    assert workbench._diff_snapshot(pre, post) == []


def test_diff_snapshot_empty_pre_returns_all_sorted() -> None:
    post = {"b.md": (1.0, 2), "a.md": (1.0, 1)}
    assert workbench._diff_snapshot({}, post) == [("a.md", 1, 1.0), ("b.md", 2, 1.0)]


def test_select_run_artifacts_prefers_files_mentioned_in_reply() -> None:
    changed = [
        (f"{_ROOT}/gen.js", 11000, 1.0),
        (f"{_ROOT}/pkg/README.md", 1500, 2.0),
        (f"{_ROOT}/广昌达营业额报告.docx", 41000, 3.0),
    ]
    reply = "Word 文档已生成：**广昌达营业额报告.docx**，内容包含四个部分。"
    assert workbench._select_run_artifacts(changed, reply) == [
        (f"{_ROOT}/广昌达营业额报告.docx", 41000),
    ]


def test_select_run_artifacts_fallback_mtime_desc_with_limit() -> None:
    # 回复没提到任何文件名 -> 按修改时间降序兜底，limit 截断。
    changed = [
        (f"{_ROOT}/old.md", 1, 1.0),
        (f"{_ROOT}/mid.md", 2, 2.0),
        (f"{_ROOT}/new.md", 3, 3.0),
    ]
    assert workbench._select_run_artifacts(changed, "已完成", limit=2) == [
        (f"{_ROOT}/new.md", 3),
        (f"{_ROOT}/mid.md", 2),
    ]


def test_select_run_artifacts_empty() -> None:
    assert workbench._select_run_artifacts([], "任意回复") == []


class _FakeFS:
    """按 {dir_rel: [items]} 树响应 list_dir 的假文件系统。"""

    def __init__(self, tree: dict) -> None:
        self.tree = tree
        self.calls: list[str] = []

    async def list_dir(self, path: str):
        self.calls.append(path)
        return self.tree.get(path)


def _patch_remote_fs(monkeypatch: pytest.MonkeyPatch, fs: _FakeFS) -> None:
    from contextlib import asynccontextmanager

    import app.services.nfs_mount as nfs_mount

    @asynccontextmanager
    async def fake_remote_fs(instance, db):
        yield fs

    monkeypatch.setattr(nfs_mount, "remote_fs", fake_remote_fs)


_ROOT = f".qwenpaw/workspace/{SESSION_ID}"


async def test_snapshot_session_files_recurses_and_skips_hidden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fs = _FakeFS({
        _ROOT: [
            {"name": "report.docx", "is_dir": False, "size": 100, "modified_at": 5.0},
            {"name": ".cache", "is_dir": True, "size": 0, "modified_at": 1.0},
            {"name": ".hidden.txt", "is_dir": False, "size": 1, "modified_at": 1.0},
            {"name": "docs", "is_dir": True, "size": 0, "modified_at": 1.0},
        ],
        f"{_ROOT}/docs": [
            {"name": "a.md", "is_dir": False, "size": 7, "modified_at": 6.0},
        ],
    })
    _patch_remote_fs(monkeypatch, fs)
    snap = await workbench._snapshot_session_files(object(), None, _ROOT)
    assert snap == {
        f"{_ROOT}/report.docx": (5.0, 100),
        f"{_ROOT}/docs/a.md": (6.0, 7),
    }
    assert f"{_ROOT}/.cache" not in fs.calls


async def test_snapshot_session_files_skips_dependency_dirs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fs = _FakeFS({
        _ROOT: [
            {"name": "report.docx", "is_dir": False, "size": 100, "modified_at": 5.0},
            {"name": "node_modules", "is_dir": True, "size": 0, "modified_at": 1.0},
            {"name": "__pycache__", "is_dir": True, "size": 0, "modified_at": 1.0},
        ],
        f"{_ROOT}/node_modules": [
            {"name": "pako.js", "is_dir": False, "size": 9, "modified_at": 2.0},
        ],
    })
    _patch_remote_fs(monkeypatch, fs)
    snap = await workbench._snapshot_session_files(object(), None, _ROOT)
    assert snap == {f"{_ROOT}/report.docx": (5.0, 100)}
    assert f"{_ROOT}/node_modules" not in fs.calls


async def test_snapshot_session_files_missing_dir_returns_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_remote_fs(monkeypatch, _FakeFS({}))
    assert await workbench._snapshot_session_files(object(), None, _ROOT) == {}


async def test_snapshot_session_files_error_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _BoomFS:
        async def list_dir(self, path: str):
            raise RuntimeError("boom")

    _patch_remote_fs(monkeypatch, _BoomFS())  # type: ignore[arg-type]
    assert await workbench._snapshot_session_files(object(), None, _ROOT) is None


async def test_snapshot_session_files_none_instance_returns_none() -> None:
    assert await workbench._snapshot_session_files(None, None, _ROOT) is None


# ── qwenpaw 工具结果成败判定 ─────────────────────────────


def test_qwenpaw_tool_result_ok() -> None:
    assert workbench._qwenpaw_tool_result_ok("File sent successfully.")
    assert workbench._qwenpaw_tool_result_ok(None)
    assert workbench._qwenpaw_tool_result_ok({"any": "shape"})
    assert not workbench._qwenpaw_tool_result_ok("Error: The file x does not exist.")
    assert not workbench._qwenpaw_tool_result_ok("  Error: Send file failed due to \nboom")


def test_send_file_tool_sets() -> None:
    # QwenPaw 交付/写文件工具名须被产物检测覆盖（对照 QwenPaw tools/__init__.py）。
    assert "send_file_to_user" in workbench._SEND_FILE_TOOLS
    for name in ("write_file", "edit_file", "append_file"):
        assert name in workbench._FILE_WRITE_TOOLS


# ── 跨会话目录：不再二次嵌套，下载按归属放行 ─────────────

# 工作台会话 id 是 uuid4，跨会话目录识别只认这个形态。
OTHER_SESSION_ID = "beea6d74-6587-48c6-a146-5737ec17305a"


def test_normalize_sandbox_relpath_keeps_other_session_dir() -> None:
    # qwenpaw 对话历史按 workspace 持久化，agent 会复用旧会话目录写文件。
    # 此时文件真实存在于旧目录，再套一层当前会话前缀只会造出死链路径。
    ws = ".qwenpaw/workspace"
    assert (
        workbench._normalize_sandbox_relpath(
            f"/root/{ws}/{OTHER_SESSION_ID}/报告.pdf", SESSION_ID, ws,
        )
        == f"{ws}/{OTHER_SESSION_ID}/报告.pdf"
    )
    assert (
        workbench._normalize_sandbox_relpath(
            f"{ws}/{OTHER_SESSION_ID}/sub/a.txt", SESSION_ID, ws,
        )
        == f"{ws}/{OTHER_SESSION_ID}/sub/a.txt"
    )


def test_normalize_sandbox_relpath_non_uuid_dir_still_namespaced() -> None:
    # 普通子目录（非会话 id 形态）仍强制落到本会话下
    ws = ".qwenpaw/workspace"
    assert (
        workbench._normalize_sandbox_relpath(f"{ws}/output/a.txt", SESSION_ID, ws)
        == f"{ws}/{SESSION_ID}/output/a.txt"
    )
    # 未带 workspace 前缀的相对路径即便首段像 uuid 也照旧命名空间化
    assert (
        workbench._normalize_sandbox_relpath(
            f"{OTHER_SESSION_ID}/a.txt", SESSION_ID, ws,
        )
        == f"{ws}/{SESSION_ID}/{OTHER_SESSION_ID}/a.txt"
    )


def test_foreign_session_dir_extraction() -> None:
    ws = ".qwenpaw/workspace"
    assert (
        workbench._foreign_session_dir(f"{ws}/{OTHER_SESSION_ID}/a.pdf", SESSION_ID, ws)
        == OTHER_SESSION_ID
    )
    # 本会话 / 普通子目录 / 非 workspace 路径都不触发查库
    assert workbench._foreign_session_dir(f"{ws}/{SESSION_ID}/a.pdf", SESSION_ID, ws) is None
    assert workbench._foreign_session_dir(f"{ws}/output/a.pdf", SESSION_ID, ws) is None
    assert workbench._foreign_session_dir("a.pdf", SESSION_ID, ws) is None
    assert workbench._foreign_session_dir("", SESSION_ID, ws) is None


def test_resolve_session_path_allows_owned_sibling_session() -> None:
    ws = ".qwenpaw/workspace"
    path = f"{ws}/{OTHER_SESSION_ID}/报告.pdf"
    # 归属校验通过（调用方已确认同用户同实例）-> 放行
    assert (
        workbench._resolve_session_path(
            SESSION_ID, path, ws, None, frozenset({OTHER_SESSION_ID}),
        )
        == path
    )
    # 未放行时仍拒绝
    with pytest.raises(ForbiddenError):
        workbench._resolve_session_path(SESSION_ID, path, ws, None)
    # 放行集合不影响穿越校验
    with pytest.raises(ForbiddenError):
        workbench._resolve_session_path(
            SESSION_ID, f"{ws}/{OTHER_SESSION_ID}/../secret", ws, None,
            frozenset({OTHER_SESSION_ID}),
        )


# ── 工具级候选与快照候选合并 ─────────────────────────────


def test_merge_artifact_candidates_prefers_snapshot_metadata() -> None:
    changed = [("a.md", 10, 1.0)]
    buffered = {"b.py": 20, "c.pdf": None}
    snapshot = {"a.md": (1.0, 10), "b.py": (2.0, 22)}
    assert workbench._merge_artifact_candidates(changed, buffered, snapshot, 9.0) == [
        ("a.md", 10, 1.0),
        ("b.py", 22, 2.0),      # 快照里有 -> 用快照的真实 size/mtime
        ("c.pdf", 0, 9.0),      # 快照没有 -> 用 fallback 时间戳
    ]


def test_merge_artifact_candidates_survives_failed_snapshot() -> None:
    # 快照扫描失败时仅靠工具级候选，也不能整轮无产物
    assert workbench._merge_artifact_candidates([], {"a.pdf": 5}, None, 7.0) == [
        ("a.pdf", 5, 7.0),
    ]


def test_merge_artifact_candidates_dedups_against_changed() -> None:
    changed = [("a.md", 10, 1.0)]
    assert workbench._merge_artifact_candidates(changed, {"a.md": 99}, None, 5.0) == [
        ("a.md", 10, 1.0),
    ]


def test_select_run_artifacts_filters_intermediate_files() -> None:
    # 生成脚本与中间 json 未被正文提及 -> 不进附件区
    candidates = workbench._merge_artifact_candidates(
        [], {"报告.json": 2800, "gen_report_pdf.py": 8300, "报告.pdf": 4400}, None, 5.0,
    )
    reply = "PDF 已生成并发给你了，文件名为 报告.pdf（4.4KB，3页）。"
    assert workbench._select_run_artifacts(candidates, reply) == [("报告.pdf", 4400)]
