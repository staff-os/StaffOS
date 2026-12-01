"""QwenPaw session operations via RemoteFS.

Counterpart to ``openclaw_session.py`` / ``hermes_session.py`` — clears a
workspace's persistent QwenPaw conversation so stale context does not leak
into future interactions after ``clear_workspace_messages``.

QwenPaw persists a conversation in three places under the agent workspace
directory (``~/.qwenpaw/workspaces/<agent_key>``; single-agent instances use
``default``):

  1. Session file  — ``sessions/[<channel>/]<safe_session_id>.json`` (may be
     prefixed with a sanitized user id), written by ``SafeJSONSession``.
  2. Scroll history — ``history.db`` (SQLite table ``conversation_history``,
     column ``session_id``), the durable recall store.
  3. Chat index    — ``chats.json`` mapping ``chat_id`` -> ``session_id``.

The bridge channel keys every conversation as
``session_id = "workspace:<workspace_id>[:<workbench_session_id>]"`` (see
``channel._session_id_for``) — the workspace prefix mirrors the Hermes bridge,
the optional suffix keeps concurrent workbench conversations on separate
QwenPaw queues. Clearing a workspace therefore matches the prefix and wipes
every conversation under it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re

from app.services.nfs_mount import RemoteFS

logger = logging.getLogger(__name__)

_HISTORY_DB_NAME = "history.db"
_CHATS_JSON_NAME = "chats.json"
_SESSIONS_DIRNAME = "sessions"

# Characters QwenPaw's ``sanitize_filename`` rewrites to ``--`` (Windows-unsafe).
_UNSAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|]')


def _session_id_for(workspace_id: str) -> str:
    return f"workspace:{workspace_id}"


def _sanitize_filename(name: str) -> str:
    """Reproduce ``qwenpaw.app.chats.session.sanitize_filename``."""
    return _UNSAFE_FILENAME_RE.sub("--", name)


async def clear_workspace_session(
    fs: RemoteFS, workspace_id: str, agent_key: str | None = None,
) -> bool:
    """Clear QwenPaw session data for a specific workspace, in one agent only.

    Removes the session files under ``workspaces/<agent_key>``, purges matching
    ``history.db`` rows and drops the ``chats.json`` entries.

    Matching is prefix-based: a workspace's conversations are keyed
    ``workspace:<id>`` (workspace-level) or ``workspace:<id>:<session>``
    (per workbench conversation), and clearing the workspace wipes all of them.

    The scope is deliberately **one** agent directory. A container can host
    several agents (see the shared-host design), each mapped to its own
    platform Instance — sweeping every directory under ``workspaces/`` would
    let one instance's "clear chat" wipe its neighbours' history.
    """
    from app.services.runtime.registries.runtime_registry import (
        agent_workspace_rel_for,
    )

    session_id = _session_id_for(workspace_id)
    safe_token = _sanitize_filename(session_id)
    cleaned = False

    ws_rel = agent_workspace_rel_for("qwenpaw", agent_key)
    sessions_rel = f"{ws_rel}/{_SESSIONS_DIRNAME}"
    if await _remove_session_files(fs, sessions_rel, safe_token):
        cleaned = True
    if await _purge_history_db(fs, f"{ws_rel}/{_HISTORY_DB_NAME}", session_id):
        cleaned = True
    if await _drop_chat_entry(fs, f"{ws_rel}/{_CHATS_JSON_NAME}", session_id):
        cleaned = True

    return cleaned


async def _remove_session_files(fs: RemoteFS, sessions_rel: str, safe_token: str) -> bool:
    """Remove ``sessions/**/<*safe_token*>.json`` (root + one channel subdir level)."""
    removed = False
    entries = await fs.list_dir(sessions_rel)
    if entries is None:
        return False

    for entry in entries:
        name = entry.get("name", "")
        if entry.get("is_dir"):
            # Channel subdirectory (e.g. ``staffos/``).
            if await _remove_session_files(fs, f"{sessions_rel}/{name}", safe_token):
                removed = True
            continue
        if name.endswith(".json") and safe_token in name:
            await fs.remove(f"{sessions_rel}/{name}")
            logger.info("Cleared QwenPaw session file: %s/%s", sessions_rel, name)
            removed = True

    return removed


_PURGE_SQL = (
    "DELETE FROM conversation_history WHERE session_id = ? OR session_id LIKE ?"
)


def _purge_history_db_local(db_path, session_id: str) -> str:
    """在**宿主机上**直接对 history.db 执行删除。阻塞调用，由调用方丢进线程。

    Docker 形态下这个文件是 bind mount 的，本进程看到的和容器里看到的是同一个
    inode——同一套 POSIX 文件锁，与容器里跑 sqlite3 的并发语义完全一致，只是不再
    需要知道容器名。共享宿主升格成编排管的服务之后，容器名恰恰是要摘掉的东西。
    """
    import sqlite3

    conn = sqlite3.connect(str(db_path), timeout=10)
    try:
        cur = conn.execute(_PURGE_SQL, (session_id, f"{session_id}:%"))
        conn.commit()
        return f"deleted {cur.rowcount}"
    except sqlite3.OperationalError as exc:
        # 表还没建、或引擎正握着写锁。两种都不该让「清空会话」整体失败
        return f"skip {exc}"
    finally:
        conn.close()


async def _purge_history_db(fs: RemoteFS, db_rel: str, session_id: str) -> bool:
    """Delete a session's rows from the scroll ``history.db`` via sqlite3."""
    if not await fs.exists(db_rel):
        return False

    host_path = getattr(fs, "host_path", None)
    if host_path is not None:
        try:
            result = await asyncio.to_thread(
                _purge_history_db_local, host_path(db_rel), session_id,
            )
            logger.info("Purged QwenPaw history.db for %s: %s", session_id, result)
            return True
        except Exception:
            logger.warning(
                "Failed to purge history.db %s for %s", db_rel, session_id, exc_info=True,
            )
            return False

    exec_command = getattr(fs, "exec_command", None)
    if exec_command is None:
        logger.debug("RemoteFS lacks exec_command; skipping history.db purge for %s", db_rel)
        return False

    script = (
        "import sqlite3, sys\n"
        "conn = sqlite3.connect(sys.argv[1])\n"
        "try:\n"
        "    c = conn.execute("
        "'DELETE FROM conversation_history WHERE session_id = ? OR session_id LIKE ?', "
        "(sys.argv[2], sys.argv[2] + ':%'))\n"
        "    conn.commit()\n"
        "    print(f'deleted {c.rowcount}')\n"
        "except sqlite3.OperationalError as exc:\n"
        "    print(f'skip {exc}')\n"
        "finally:\n"
        "    conn.close()\n"
    )
    try:
        result = await exec_command([
            "python3", "-c", script, f"/root/{db_rel}", session_id,
        ])
        logger.info("Purged QwenPaw history.db for %s: %s", session_id, (result or "").strip())
        return True
    except Exception:
        logger.warning("Failed to purge history.db %s for %s", db_rel, session_id, exc_info=True)
        return False


async def _drop_chat_entry(fs: RemoteFS, chats_rel: str, session_id: str) -> bool:
    """Remove ``chats.json`` entries mapping to ``session_id`` or its sub-sessions."""
    raw = await fs.read_text(chats_rel)
    if not raw:
        return False
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        logger.warning("Failed to parse %s while clearing chat entry", chats_rel)
        return False
    if not isinstance(data, dict):
        return False

    chats = data.get("chats")
    if not isinstance(chats, list):
        return False

    def _matches(chat: object) -> bool:
        if not isinstance(chat, dict):
            return False
        sid = chat.get("session_id")
        return isinstance(sid, str) and (
            sid == session_id or sid.startswith(f"{session_id}:")
        )

    kept = [c for c in chats if not _matches(c)]
    if len(kept) == len(chats):
        return False

    data["chats"] = kept
    await fs.write_text(chats_rel, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    logger.info("Removed %d chats.json entry(ies) for %s", len(chats) - len(kept), session_id)
    return True
