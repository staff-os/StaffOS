"""会话沙箱产物识别——把 agent 写出的文件登记成可下载的产物。

两条链路共用：工作台单聊（``api/portal/workbench.py``）与全局调度编排
（``services/dispatch/orchestrator.py``）。调度会话不绑实例，每轮委派各自在被委派
实例的沙箱里干活，但两边识别产物的口径必须一致——同一套写文件工具名单、同一套
路径归一化、同一份「本次会话专属目录」的提示文案。

放在 service 层是因为 orchestrator 不能反向 import API 层。快照 diff 部分早已
出于同样理由提到了 ``sandbox_snapshot``，这里补齐剩下的工具级检测与产物构造。
"""

from __future__ import annotations

import mimetypes
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

if TYPE_CHECKING:
    from app.schemas.agent_event import Artifact

# 写文件类工具（含别名，小写比较）。这些工具成功执行后，把目标文件登记为产物。
FILE_WRITE_TOOLS = frozenset({
    "write_file", "write",
    "edit_file", "edit",
    "edit_notebook", "notebookedit",
    "append_file",
})

# QwenPaw 的交付工具：agent 主动把文件发送给用户（对照 QwenPaw 原生前端的
# "Send xxx.docx" 展示）。入参 file_path 即交付文件，成功后立即登记为产物，
# 让下载链接随工具结果实时出现在回复里，不必等 run 结束的快照 diff。
SEND_FILE_TOOLS = frozenset({"send_file_to_user"})

# 从工具入参里提取目标文件路径的候选 key，对齐 openclaw tool-mutation.ts。
FILE_PATH_ARG_KEYS = ("file_path", "filePath", "path", "filepath", "file")

# Agent 工作区相对根（openclaw 默认值）。其他引擎按 runtime 动态计算，见
# runtime_registry.workspace_rel_for_runtime()。相对路径据此解析。
AGENT_WORKSPACE_REL = ".openclaw/workspace"

# 会话标识校验：仅允许 UUID、kebab-case 等无分隔符字符，避免路径穿越。
SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")

# 会话目录识别：工作台会话 id 是 uuid4（见 models.base.BaseModel.id），据此判断
# agent 给的路径首段是"另一个会话目录"还是普通子目录（如 output/）。
SESSION_DIR_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
)


def session_dir_prompt(workspace_rel: str, session_id: str) -> str:
    """告知 agent 本次会话的专属文件目录。

    产物识别靠快照 diff 这个目录，agent 不写进来就找不到——所以这段提示是产物
    链路的前提，不是可选的润色。两条链路共用同一份文案，避免措辞漂移导致其中
    一条链路的 agent 写错地方。
    """
    return _dir_prompt("本次会话", f"{workspace_rel}/{session_id}")


def group_root_rel(workspace_rel: str, workspace_id: str) -> str:
    """群组专属文件目录（相对 pod ``/root/``）。

    群聊常规链路（``tunnel/adapter._do_deliver``）与调度委派共用同一个落点：
    同一个群里两条链路各写各的目录，产物只有其中一条能被识别出来。
    """
    return f"{workspace_rel}/group/{workspace_id}"


def group_dir_prompt(workspace_rel: str, workspace_id: str) -> str:
    """告知 agent 本群组的专属文件目录。与 ``session_dir_prompt`` 同理。"""
    return _dir_prompt("本群组", group_root_rel(workspace_rel, workspace_id))


def _dir_prompt(scope: str, root_rel: str) -> str:
    return (
        f"{scope}的专属文件目录是 /root/{root_rel}/，"
        "你生成或保存的所有文件（含脚本临时产出）都必须写入该目录，"
        "目录不存在时先创建；禁止直接写入其上层 workspace 根目录。"
        "回复结束后平台会自动把该目录下本轮新增的文件作为可下载附件展示在"
        "你的回复下方，因此生成文件后直接告知用户文件名即可，"
        "不要在回复中编造下载链接或路径。"
    )


def extract_file_path_arg(args: dict[str, Any]) -> str | None:
    """从工具入参里取目标文件路径（按候选 key 顺序）。"""
    for key in FILE_PATH_ARG_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def qwenpaw_tool_result_ok(result: Any) -> bool:
    """QwenPaw 链路工具结果的成败判定。

    bridge 恒发 ok=True（QwenPaw 工具失败不置错误位），失败只体现为输出文本
    以 ``Error`` 开头（QwenPaw 内置工具的统一约定，见 file_io.py / send_file.py）。
    """
    return not (isinstance(result, str) and result.lstrip().startswith("Error"))


def normalize_sandbox_relpath(
    raw: str, session_id: str, workspace_rel: str = AGENT_WORKSPACE_REL,
) -> str | None:
    """把工具 file_path 归一化为带 session 隔离的沙箱相对路径（相对 pod /root/）。

    相对路径强制落到 ``{workspace_rel}/{session_id}/`` 子目录下，保证同一 AI 员工
    实例下不同会话的文件物理隔离。

    - 绝对路径 ``/root/X`` -> ``{workspace_rel}/{session_id}/X``
    - 其他绝对路径 ``/X`` -> ``{workspace_rel}/{session_id}/X``
    - 相对路径 ``X`` -> ``{workspace_rel}/{session_id}/X``
    - 已限定到 workspace 下**其他会话**目录的路径 ``{workspace_rel}/{other}/X``
      -> 原样返回。qwenpaw 的对话历史按 workspace 持久化，agent 会看到旧轮次的
      系统提示并复用旧会话目录；此时文件真实存在于旧目录，再套一层当前会话
      前缀只会造出不存在的路径（产物成死链）。下载端点按会话归属放行。

    含 ``..`` 段视为非法，返回 None（下载端点同样会拒绝）。
    """
    if not raw or not session_id or not SESSION_ID_PATTERN.match(session_id):
        return None
    stripped = _strip_workspace_prefix(raw, workspace_rel)
    if stripped is None:
        return None
    p, had_ws_prefix = stripped
    # agent 已按系统提示写入本会话子目录时不再重复添加前缀
    if p.startswith(session_id + "/"):
        return f"{workspace_rel}/{p}"
    head, _, rest = p.partition("/")
    if had_ws_prefix and rest and SESSION_DIR_PATTERN.match(head):
        # agent 显式指定了 workspace 下另一个会话目录：保留真实路径
        return f"{workspace_rel}/{p}"
    return f"{workspace_rel}/{session_id}/{p}"


def normalize_group_relpath(
    raw: str, workspace_id: str, workspace_rel: str = AGENT_WORKSPACE_REL,
) -> str | None:
    """把工具 file_path 归一化为群组目录下的沙箱相对路径。

    与 ``normalize_sandbox_relpath`` 同一套清洗，只是隔离前缀换成
    ``group/{workspace_id}``：群聊里干活的所有员工共享这一个目录。

    归一化给出的是「按目录约定应该在哪」。agent 常无视约定直接写在 workspace
    根，此时这条路径探不到文件，调用方还要按 ``workspace_relpath`` 再兜一次。
    """
    if not raw or not workspace_id or not SESSION_ID_PATTERN.match(workspace_id):
        return None
    stripped = _strip_workspace_prefix(raw, workspace_rel)
    if stripped is None:
        return None
    p, _ = stripped
    group_rel = f"group/{workspace_id}"
    if p == group_rel or p.startswith(group_rel + "/"):
        return f"{workspace_rel}/{p}"
    return f"{workspace_rel}/{group_rel}/{p}"


def workspace_relpath(
    raw: str, workspace_rel: str = AGENT_WORKSPACE_REL,
) -> str | None:
    """把 agent 给的路径按字面解析到 workspace 根下，不套任何隔离前缀。

    专供兜底探测：agent 说「在项目根目录下创建了 X」时，文件真实位置就是这里。
    """
    stripped = _strip_workspace_prefix(raw, workspace_rel)
    if stripped is None:
        return None
    return f"{workspace_rel}/{stripped[0]}"


def _strip_workspace_prefix(raw: str, workspace_rel: str) -> tuple[str, bool] | None:
    """把 agent 给的路径清成「相对 workspace 根」的形式。

    返回 ``(path, 原路径是否已带 workspace 前缀)``；穿越路径、指向 workspace
    根本身、清完为空的一律返回 None。
    """
    p = (raw or "").strip().replace("\\", "/")
    if not p:
        return None
    if p.startswith("/root/"):
        p = p[len("/root/"):]
    elif p == "/root":
        return None
    elif p.startswith("/"):
        p = p.lstrip("/")
    # 清掉冗余的 ``.`` 与空段：agent 常写 ``./out/a.docx``，留着这段归一化出来的
    # 路径 probe 不到文件，产物就白丢了。
    segments = [seg for seg in p.split("/") if seg and seg != "."]
    if not segments or ".." in segments:
        return None
    p = "/".join(segments)
    # 去除 agent 可能已带上的 workspace 前缀，避免重复嵌套
    ws_prefix = workspace_rel + "/"
    had_ws_prefix = p.startswith(ws_prefix)
    if had_ws_prefix:
        p = p[len(ws_prefix):]
    elif p == workspace_rel:
        return None
    if not p:
        return None
    return p, had_ws_prefix


def build_file_artifact(
    session_id: str,
    rel_path: str,
    size: int | None,
    instance_id: str | None = None,
) -> Artifact:
    """据沙箱相对路径构造带可下载 URL 的文件产物。

    ``instance_id`` 只在调度会话下传：那种会话不绑实例，下载端点无从推断该去哪个
    沙箱取文件，得由产物 URL 自己带上；同一轮可能有多位员工写出同名文件，产物 id
    也要加实例前缀才不互相顶掉。单聊会话传 None，id 与 URL 与历史产物保持一致。
    """
    from app.schemas.agent_event import Artifact, ArtifactKind

    name = rel_path.rsplit("/", 1)[-1]
    mime, _ = mimetypes.guess_type(name)
    url = (
        f"/workbench/files/download?session_id={quote(session_id, safe='')}"
        f"&path={quote(rel_path, safe='')}"
    )
    metadata: dict[str, Any] = {"path": rel_path}
    artifact_id = f"file:{rel_path}"
    if instance_id:
        url += f"&instance_id={quote(instance_id, safe='')}"
        metadata["instance_id"] = instance_id
        artifact_id = f"file:{instance_id}:{rel_path}"
    return Artifact(
        id=artifact_id,
        kind=ArtifactKind.FILE,
        name=name,
        url=url,
        mime_type=mime,
        size=size,
        metadata=metadata,
    )


def group_file_download_url(
    workspace_id: str, instance_id: str, rel_path: str,
) -> str:
    """群组目录文件的下载 URL。

    不能用 ``build_file_artifact`` 那条 ``/workbench/files/download``：它经
    ``_resolve_session_path`` 按会话隔离校验路径，workspace 下非本会话的路径
    （群组目录正是如此）一律 403。
    """
    return (
        f"/workspaces/{quote(workspace_id, safe='')}/agent-files/download"
        f"?instance_id={quote(instance_id, safe='')}"
        f"&path={quote(rel_path, safe='')}"
    )


def build_group_file_attachment(
    workspace_id: str, instance_id: str, rel_path: str, size: int | None,
) -> dict[str, Any]:
    """群聊消息的 ``agent_file`` 附件。群聊常规链路与调度委派共用。"""
    name = rel_path.rsplit("/", 1)[-1]
    mime, _ = mimetypes.guess_type(name)
    return {
        "type": "agent_file",
        "name": name,
        "size": size,
        "content_type": mime,
        "path": rel_path,
        "instance_id": instance_id,
        "url": group_file_download_url(workspace_id, instance_id, rel_path),
    }


def build_group_file_artifact(
    workspace_id: str, instance_id: str, rel_path: str, size: int | None,
) -> Artifact:
    """群组目录产物的 Artifact（下载 URL 与群聊消息附件同一个端点）。"""
    from app.schemas.agent_event import Artifact, ArtifactKind

    name = rel_path.rsplit("/", 1)[-1]
    mime, _ = mimetypes.guess_type(name)
    return Artifact(
        id=f"file:{instance_id}:{rel_path}",
        kind=ArtifactKind.FILE,
        name=name,
        url=group_file_download_url(workspace_id, instance_id, rel_path),
        mime_type=mime,
        size=size,
        metadata={
            "path": rel_path,
            "instance_id": instance_id,
            "workspace_id": workspace_id,
        },
    )
