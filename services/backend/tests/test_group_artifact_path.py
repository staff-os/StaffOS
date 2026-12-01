"""群组产物路径归一化与群聊附件下载白名单的单元测试。

调度委派与群聊常规链路共用群组专属目录，两边的路径口径必须一致；下载端点的
白名单是越权边界，改动要有断言兜着。
"""

from app.api.workspaces import _group_file_allowed
from app.services.session_artifacts import (
    build_group_file_attachment,
    group_dir_prompt,
    group_root_rel,
    normalize_group_relpath,
    workspace_relpath,
)

WS = ".openclaw/workspace"
GROUP_ID = "11111111-2222-3333-4444-555555555555"
OTHER_GROUP_ID = "99999999-8888-7777-6666-555555555555"
SESSION_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def test_normalize_group_relpath_resolves_into_group_dir() -> None:
    assert (
        normalize_group_relpath("report.md", GROUP_ID, WS)
        == f"{WS}/group/{GROUP_ID}/report.md"
    )
    assert (
        normalize_group_relpath("out/a.docx", GROUP_ID, WS)
        == f"{WS}/group/{GROUP_ID}/out/a.docx"
    )
    assert (
        normalize_group_relpath(f"/root/{WS}/x.md", GROUP_ID, WS)
        == f"{WS}/group/{GROUP_ID}/x.md"
    )


def test_normalize_group_relpath_strips_redundant_dot_segments() -> None:
    # agent 常写 ./out/a.docx，留着 . 段会让归一化出来的路径 probe 不到文件
    assert (
        normalize_group_relpath("./out/a.docx", GROUP_ID, WS)
        == f"{WS}/group/{GROUP_ID}/out/a.docx"
    )


def test_normalize_group_relpath_dedups_existing_group_prefix() -> None:
    assert (
        normalize_group_relpath(f"{WS}/group/{GROUP_ID}/a.md", GROUP_ID, WS)
        == f"{WS}/group/{GROUP_ID}/a.md"
    )
    assert (
        normalize_group_relpath(f"/root/{WS}/group/{GROUP_ID}/a.md", GROUP_ID, WS)
        == f"{WS}/group/{GROUP_ID}/a.md"
    )


def test_normalize_group_relpath_rejects_traversal_and_empty() -> None:
    assert normalize_group_relpath("../../etc/passwd", GROUP_ID, WS) is None
    assert normalize_group_relpath("a/../../b", GROUP_ID, WS) is None
    assert normalize_group_relpath(WS, GROUP_ID, WS) is None
    assert normalize_group_relpath("", GROUP_ID, WS) is None
    assert normalize_group_relpath("a.md", "bad/id", WS) is None


def test_workspace_relpath_keeps_agent_literal_location() -> None:
    """兜底探测用：agent 说「在项目根目录下创建了 X」时文件的真实位置。"""
    assert (
        workspace_relpath("architecture-diagram-skill/SKILL.md", WS)
        == f"{WS}/architecture-diagram-skill/SKILL.md"
    )
    assert workspace_relpath(f"/root/{WS}/a.md", WS) == f"{WS}/a.md"
    assert workspace_relpath("../x", WS) is None


def test_group_dir_prompt_points_at_group_root() -> None:
    assert group_root_rel(WS, GROUP_ID) == f"{WS}/group/{GROUP_ID}"
    assert f"/root/{WS}/group/{GROUP_ID}/" in group_dir_prompt(WS, GROUP_ID)


def test_build_group_file_attachment_uses_group_download_endpoint() -> None:
    """群组目录不能走 /workbench/files/download —— 那条按会话隔离校验，一律 403。"""
    att = build_group_file_attachment(
        GROUP_ID, "inst-1", f"{WS}/group/{GROUP_ID}/报告.docx", 123,
    )
    assert att["type"] == "agent_file"
    assert att["name"] == "报告.docx"
    assert att["instance_id"] == "inst-1"
    assert att["url"].startswith(
        f"/workspaces/{GROUP_ID}/agent-files/download?instance_id=inst-1&path="
    )
    assert "%E6%8A%A5%E5%91%8A" in att["url"]


def test_group_file_allowed_accepts_group_dir_and_workspace_root() -> None:
    assert _group_file_allowed(f"{WS}/group/{GROUP_ID}/a.md", WS, GROUP_ID)
    # agent 无视目录约定写在 workspace 根，产物登记会兜底捞回来，下载也要放行
    assert _group_file_allowed(f"{WS}/a.md", WS, GROUP_ID)
    assert _group_file_allowed(f"{WS}/skill/SKILL.md", WS, GROUP_ID)


def test_group_file_allowed_blocks_cross_group_and_cross_session() -> None:
    assert not _group_file_allowed(f"{WS}/group/{OTHER_GROUP_ID}/a.md", WS, GROUP_ID)
    assert not _group_file_allowed(f"{WS}/{SESSION_ID}/a.md", WS, GROUP_ID)
    assert not _group_file_allowed(f"{WS}/../etc/passwd", WS, GROUP_ID)
    assert not _group_file_allowed(WS, WS, GROUP_ID)
    assert not _group_file_allowed("etc/passwd", WS, GROUP_ID)
    assert not _group_file_allowed(f"{WS}/group", WS, GROUP_ID)
