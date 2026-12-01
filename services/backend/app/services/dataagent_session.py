"""DataAgent session operations via RemoteFS.

Counterpart to ``openclaw_session.py`` / ``hermes_session.py`` /
``qwenpaw_session.py`` — clears a workspace's persistent DataAgent conversation
so stale context does not leak into future interactions after
``clear_workspace_messages``.

A conversation lives in three places under the data directory
(``~/.data-agent``):

  1. Bridge binding — ``adapter-sessions.json``, the ``chatId -> {sessionId,
     workDir}`` map maintained by ``adapters/common/session-store.ts``. The
     bridge keys every conversation as ``workspace:<workspace_id>`` or
     ``workspace:<workspace_id>:<workbench_session_id>`` (see
     ``bridges/dataagent/src/session.ts::chatIdFor``), so a workspace is a
     prefix match.
  2. Transcript — ``projects/<sanitized_work_dir>/<sessionId>.jsonl``, written
     by the CLI and read back by ``sessionService``.
  3. Work dir — ``workspace/<session_key>/``, the session's own cwd (see
     ``bridges/dataagent/src/channel.ts::resolveWorkDir``). **This one is
     specific to dataagent**: the other engines run every conversation in one
     shared workspace dir, so there is nothing per-session to remove. Here the
     directory belongs to exactly one conversation and holds its files.

Dropping the binding alone is enough to give the next turn a clean context (the
bridge just creates a new session), but the transcripts and the work dir are
deleted too so "clear chat" does not silently leave the content on disk.
"""

from __future__ import annotations

import json
import logging

from app.services.nfs_mount import RemoteFS

logger = logging.getLogger(__name__)

_DATA_DIR_REL = ".data-agent"
_SESSION_STORE_REL = f"{_DATA_DIR_REL}/adapter-sessions.json"
_PROJECTS_DIR_REL = f"{_DATA_DIR_REL}/projects"
#: 会话工作目录的根。必须与 ``workspace_rel_for_runtime("dataagent")`` 以及
#: bridge 的 ``config.defaultWorkDir`` 指的是同一个地方——三边任何一边改了路径，
#: 这里删不到东西（只会少删，不会误删，见 ``_workspace_subdir_rel``）。
_WORKSPACE_DIR_REL = f"{_DATA_DIR_REL}/workspace"


def _chat_id_prefix(workspace_id: str) -> str:
    return f"workspace:{workspace_id}"


async def clear_workspace_session(fs: RemoteFS, workspace_id: str) -> bool:
    """Clear DataAgent session data for one workspace.

    Matching is prefix-based: a workspace's conversations are keyed
    ``workspace:<id>`` (workspace-level) or ``workspace:<id>:<session>``
    (per workbench conversation), and clearing the workspace wipes all of them.
    """
    prefix = _chat_id_prefix(workspace_id)
    session_ids, work_dirs = await _drop_session_bindings(fs, prefix)
    if not session_ids and not work_dirs:
        return False

    await _remove_transcripts(fs, session_ids)
    await _remove_work_dirs(fs, work_dirs)
    return True


async def _drop_session_bindings(
    fs: RemoteFS, prefix: str,
) -> tuple[list[str], list[str]]:
    """Remove matching entries from ``adapter-sessions.json``.

    Returns ``(session_ids, work_dirs)`` of the removed entries — both are
    needed to clean up what the conversation left on disk, and the binding is
    the only place that records them.
    """
    raw = await fs.read_text(_SESSION_STORE_REL)
    if not raw:
        return [], []
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        logger.warning("Failed to parse %s while clearing session", _SESSION_STORE_REL)
        return [], []
    if not isinstance(data, dict):
        return [], []

    matched: list[str] = []
    work_dirs: list[str] = []
    kept: dict = {}
    for chat_id, entry in data.items():
        if chat_id == prefix or chat_id.startswith(f"{prefix}:"):
            session_id = entry.get("sessionId") if isinstance(entry, dict) else None
            if isinstance(session_id, str) and session_id:
                matched.append(session_id)
            work_dir = entry.get("workDir") if isinstance(entry, dict) else None
            if isinstance(work_dir, str) and work_dir:
                work_dirs.append(work_dir)
            continue
        kept[chat_id] = entry

    if len(kept) == len(data):
        return [], []

    await fs.write_text(
        _SESSION_STORE_REL, json.dumps(kept, ensure_ascii=False, indent=2) + "\n",
    )
    logger.info(
        "Removed %d DataAgent session binding(s) under %s", len(data) - len(kept), prefix,
    )
    return matched, work_dirs


def _workspace_subdir_rel(work_dir: str) -> str | None:
    """归一化绑定里的 ``workDir``，不是会话独占目录时返回 ``None``。

    绑定里存的是**容器内绝对路径**（``/root/.data-agent/workspace/<key>``）。
    ``PodFS`` 会把传进来的路径直接拼到 ``/root/`` 后面，绝对路径原样递过去就成了
    ``/root//root/...``，所以必须先剥掉前缀。

    返回 ``None`` 的三种情况都不能删：

    - 不在 ``workspace/`` 之下——``DATA_AGENT_DEFAULT_WORKSPACE`` 被改到别处时会
      落到这里。平台不认识的目录宁可留着，也不该拿引擎写进来的字符串当 ``rm -rf``
      的参数
    - 正好是 ``workspace/`` 本身——``sessionKey`` 为空时会话就绑在根上
      （见 ``resolveWorkDir``），那是所有会话共用的目录
    - 路径里有 ``..``——绕出去就不再是这条会话的地盘了
    """
    rel = work_dir.strip().removeprefix("/root/").strip("/")
    prefix = f"{_WORKSPACE_DIR_REL}/"
    if not rel.startswith(prefix):
        return None
    leaf = rel[len(prefix):]
    if not leaf or ".." in leaf.split("/"):
        return None
    return rel


async def _remove_work_dirs(fs: RemoteFS, work_dirs: list[str]) -> None:
    """删除这些会话独占的工作目录。

    dataagent 一条会话一个工作目录，平台给 agent 的产物目录提示指的也是这里。
    清空会话消息时目录不跟着删就是纯残留：消息连同挂在上面的产物都已经不再展示，
    文件却还占着实例磁盘，而且同名会话重开时 agent 会读到上一轮的中间文件。

    消息那边是软删，这里是真删——与 ``openclaw_session.clear_main_session`` 清空
    转录文件的口径一致：磁盘上的东西按「清空聊天记录」的字面意思清掉。

    删不掉不抛异常——清会话的主线是断上下文，磁盘清理失败不该让整个操作失败
    （调用方 ``clear_workspace_messages`` 会把实例记进 ``restart_failures``）。
    """
    for rel in sorted({r for d in work_dirs if (r := _workspace_subdir_rel(d))}):
        try:
            await fs.remove(rel)
        except Exception as e:
            logger.warning("Failed to remove DataAgent work dir %s: %s", rel, e)
            continue
        logger.info("Cleared DataAgent work dir: %s", rel)

    skipped = [d for d in work_dirs if _workspace_subdir_rel(d) is None]
    if skipped:
        logger.info(
            "Kept %d DataAgent work dir(s) outside the session workspace: %s",
            len(skipped), skipped,
        )


async def _remove_transcripts(fs: RemoteFS, session_ids: list[str]) -> None:
    """Delete ``projects/<dir>/<sessionId>.jsonl`` for each session id.

    The project directory is derived from the session's work dir by DataAgent's
    own sanitizer, which the platform does not reproduce — scanning the project
    directories is both simpler and robust to that naming changing upstream.
    """
    project_dirs = await fs.list_dir(_PROJECTS_DIR_REL)
    if not project_dirs:
        return

    wanted = {f"{sid}.jsonl" for sid in session_ids}
    for entry in project_dirs:
        if not entry.get("is_dir"):
            continue
        dir_name = entry.get("name", "")
        files = await fs.list_dir(f"{_PROJECTS_DIR_REL}/{dir_name}")
        if not files:
            continue
        for file_entry in files:
            name = file_entry.get("name", "")
            if name in wanted:
                await fs.remove(f"{_PROJECTS_DIR_REL}/{dir_name}/{name}")
                logger.info("Cleared DataAgent transcript: %s/%s", dir_name, name)
