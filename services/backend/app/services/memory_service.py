"""Cross-engine memory file read/write service.

Accesses the agent workspace's ``memory/`` and ``digest/`` directories via
RemoteFS (DockerFS / PodFS), providing a unified interface for reading
long-term memories, building context prompts, and extracting new memories
from conversations.

Memory file layout (per agent workspace):
    memory/YYYY-MM-DD/<timestamp>.md   — daily memory files
    digest/summary.md                  — consolidated summary (QwenPaw auto_dream)
    digest/interests.yaml              — interest topics (QwenPaw only)

All file paths are relative to the agent workspace root, resolved via
``agent_workspace_rel_for(runtime, agent_key)``.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenError
from app.models.instance import Instance
from app.models.memory_write_record import MemoryWriteRecord
from app.schemas.memory import DigestSummary, MemoryEntry
from app.services.nfs_mount import NFSMountError, remote_fs

logger = logging.getLogger(__name__)

MEMORY_DIR = "memory"
DIGEST_DIR = "digest"
INTERESTS_FILE = "digest/interests.yaml"

_MAX_CONTEXT_CHARS = 2000
_SUMMARY_PREVIEW_CHARS = 100
_MAX_LIST_ENTRIES = 50
_FRONT_MATTER_RE = re.compile(
    r"^---\s*\n(.*?\n)---\s*\n?(.*)", re.DOTALL,
)


# redact 之后留在文件里的东西。内容没了，文件还在 —— 抹掉的事实本身也是审计的
# 一部分，直接删文件反而看不出「这里曾经有过什么」。
REDACTED_MARKER = "[内容已抹除]"


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def ensure_memory_writable(instance: Instance) -> None:
    """记忆只读时拒绝写入。所有写路径的第一句。

    只读是一项**策略**，不是提示词里的请求 —— 官方那条记忆注入警告的落法就是
    这个：处理不可信输入的员工，让它把内容写进长期记忆等于把一次性的注入变成
    常驻的。
    """
    if getattr(instance, "memory_read_only", False):
        raise ForbiddenError(
            "该 AI 员工的记忆为只读，无法写入",
            "errors.memory.read_only",
        )


async def record_memory_write(
    db: AsyncSession,
    instance: Instance,
    *,
    path: str,
    content: str,
    actor: str,
    source: str,
    action: str = "write",
) -> None:
    """落一条不可变的写入审计行。**记不上不该让写入本身失败**。

    只存 sha256 不存内容：记忆里可能有敏感信息，复制进数据库等于又多一份要保护
    的副本，而审计要回答的是「有没有被动过」。
    """
    try:
        db.add(MemoryWriteRecord(
            instance_id=instance.id,
            path=path,
            action=action,
            content_hash=_content_hash(content),
            size=len(content.encode("utf-8")),
            actor=actor,
            source=source,
        ))
        await db.commit()
    except Exception:  # noqa: BLE001
        logger.warning(
            "failed to record memory write for instance %s path %s",
            instance.id, path, exc_info=True,
        )


async def write_memory_path(
    instance: Instance,
    db: AsyncSession,
    *,
    path: str,
    content: str,
    actor: str,
    source: str,
    action: str = "write",
) -> None:
    """写一个记忆文件的**唯一入口**：先过只读闸，写完落审计行。

    三条写路径（``write_memory``、``extract_and_save``、memory API 的
    ``write_memory_file``）全部收口到这里。API 那条以前直接开 ``remote_fs`` 写，
    绕开了 service —— 不收口的话审计行必漏，而漏了没人会发现。

    *path* 是完整的 workspace 相对路径（已含 workspace root）。
    """
    ensure_memory_writable(instance)
    async with remote_fs(instance, db) as fs:
        await fs.write_text(path, content)
    await record_memory_write(
        db, instance, path=path, content=content,
        actor=actor, source=source, action=action,
    )


async def redact_memory(
    instance: Instance,
    db: AsyncSession,
    *,
    path: str,
    actor: str,
) -> None:
    """抹掉一个记忆文件的内容，留下审计痕。

    与删除的区别：文件还在，审计行记的是 ``redact``。删掉的话「这里曾经有过
    什么」这件事本身也一起没了，而那正是事后要查的。

    **只读实例也允许 redact**：只读拦的是「往里写新东西」，抹掉已有的敏感内容是
    相反方向的操作，拦它没有道理。
    """
    async with remote_fs(instance, db) as fs:
        await fs.write_text(path, REDACTED_MARKER + "\n")
    await record_memory_write(
        db, instance, path=path, content=REDACTED_MARKER,
        actor=actor, source="manual", action="redact",
    )


def _workspace_root(instance: Instance) -> str:
    """Return the agent workspace relative path for this instance."""
    from app.services.runtime.registries.runtime_registry import (
        agent_workspace_rel_for,
    )
    return agent_workspace_rel_for(instance.runtime, getattr(instance, "agent_key", None))


def _parse_front_matter(raw: str) -> tuple[str, str]:
    """Extract title and body from YAML front matter.

    Returns (title, body). If no front matter, title is empty and body is
    the full content.
    """
    match = _FRONT_MATTER_RE.match(raw)
    if match:
        meta_text, body = match.groups()
        title = ""
        for line in meta_text.splitlines():
            line = line.strip()
            if line.startswith("title:"):
                title = line[len("title:"):].strip().strip('"').strip("'")
                break
        return title, body.strip()
    return "", raw.strip()


async def read_memory_files(
    instance: Instance, db: AsyncSession, *, limit: int = 10,
) -> list[MemoryEntry]:
    """Scan ``memory/`` directory and return recent memory entries.

    Walks ``memory/YYYY-MM-DD/*.md`` subdirectories, sorts by path descending
    (newest first), and returns up to *limit* entries. Returns an empty list
    if the directory does not exist or is empty.
    """
    ws_root = _workspace_root(instance)
    memory_root = f"{ws_root}/{MEMORY_DIR}"

    try:
        async with remote_fs(instance, db) as fs:
            date_dirs = await fs.list_dir(memory_root)
            if not date_dirs:
                return []

            entries: list[MemoryEntry] = []
            # Sort date directories descending (newest first)
            date_dirs.sort(key=lambda d: d.get("name", ""), reverse=True)

            for date_dir in date_dirs:
                if not date_dir.get("is_dir"):
                    continue
                dir_name = date_dir.get("name", "")
                dir_path = f"{memory_root}/{dir_name}"

                files = await fs.list_dir(dir_path)
                if not files:
                    continue

                # Sort files descending (newest timestamp first)
                files.sort(key=lambda f: f.get("name", ""), reverse=True)

                for f in files:
                    if f.get("is_dir"):
                        continue
                    name = f.get("name", "")
                    if not name.endswith((".md", ".txt")):
                        continue

                    file_path = f"{dir_path}/{name}"
                    raw = await fs.read_text(file_path)
                    if raw is None:
                        continue

                    title, body = _parse_front_matter(raw)
                    created_at = None
                    try:
                        # Parse date from directory name (YYYY-MM-DD)
                        created_at = datetime.strptime(dir_name, "%Y-%m-%d").replace(
                            tzinfo=timezone.utc,
                        )
                    except ValueError:
                        pass

                    entries.append(MemoryEntry(
                        path=file_path,
                        title=title or name,
                        content=body,
                        created_at=created_at,
                    ))

                    if len(entries) >= limit:
                        return entries

            return entries
    except NFSMountError:
        logger.warning("read_memory_files: cannot connect to instance %s", instance.id)
        return []
    except Exception as e:
        logger.warning("read_memory_files failed for instance %s: %s", instance.id, e)
        return []


async def read_digest(
    instance: Instance, db: AsyncSession,
) -> DigestSummary | None:
    """Read the ``digest/`` directory for consolidated summary and interests.

    Only engines with their own memory system (QwenPaw's auto_dream) produce
    digest files. For other engines, returns None.
    """
    from app.services.runtime.registries.runtime_registry import spec_of

    if not spec_of(instance.runtime).has_native_memory:
        return None

    ws_root = _workspace_root(instance)
    digest_root = f"{ws_root}/{DIGEST_DIR}"

    try:
        async with remote_fs(instance, db) as fs:
            # Read interests.yaml
            interests: list[str] = []
            interests_raw = await fs.read_text(f"{ws_root}/{INTERESTS_FILE}")
            if interests_raw:
                for line in interests_raw.splitlines():
                    line = line.strip()
                    if line.startswith("- "):
                        interests.append(line[2:].strip().strip('"').strip("'"))

            # Read summary.md (newest in digest/)
            summary = ""
            last_dream_at = None
            digest_items = await fs.list_dir(digest_root)
            if digest_items:
                # Find the newest .md file
                md_files = [
                    item for item in digest_items
                    if not item.get("is_dir")
                    and item.get("name", "").endswith(".md")
                ]
                md_files.sort(key=lambda f: f.get("modified_at", 0), reverse=True)
                if md_files:
                    summary_raw = await fs.read_text(
                        f"{digest_root}/{md_files[0]['name']}",
                    )
                    if summary_raw:
                        summary = summary_raw.strip()
                    last_dream_at = datetime.fromtimestamp(
                        md_files[0].get("modified_at", 0), tz=timezone.utc,
                    ) if md_files[0].get("modified_at") else None

            if not summary and not interests:
                return None

            return DigestSummary(
                summary=summary,
                interests=interests,
                last_dream_at=last_dream_at,
            )
    except NFSMountError:
        logger.warning("read_digest: cannot connect to instance %s", instance.id)
        return None
    except Exception as e:
        logger.warning("read_digest failed for instance %s: %s", instance.id, e)
        return None


async def write_memory(
    instance: Instance,
    db: AsyncSession,
    *,
    content: str,
    title: str = "",
    actor: str = "agent",
) -> str:
    """Write a memory file to ``memory/YYYY-MM-DD/<timestamp>.md``.

    Returns the relative path of the written file.
    """
    ws_root = _workspace_root(instance)
    now = datetime.now(timezone.utc)
    date_dir = now.strftime("%Y-%m-%d")
    timestamp = now.strftime("%H%M%S")
    file_path = f"{ws_root}/{MEMORY_DIR}/{date_dir}/{timestamp}.md"

    # Build file content with front matter
    title_str = title or "Memory"
    file_content = f"---\ntitle: {title_str}\ncreated_at: {now.isoformat()}\nsource: manual\n---\n\n{content}\n"

    try:
        await write_memory_path(
            instance, db, path=file_path, content=file_content,
            actor=actor, source="manual",
        )
        logger.info("write_memory: wrote %s for instance %s", file_path, instance.id)
        return file_path
    except NFSMountError:
        logger.warning("write_memory: cannot connect to instance %s", instance.id)
        raise
    except Exception as e:
        logger.error("write_memory failed for instance %s: %s", instance.id, e)
        raise


async def build_memory_context(
    instance: Instance,
    db: AsyncSession,
    *,
    max_chars: int = _MAX_CONTEXT_CHARS,
) -> str:
    """Read memories and format them as a text block for system prompt injection.

    Returns an empty string if no memories are available. The output is
    truncated to *max_chars*.
    """
    entries = await read_memory_files(instance, db, limit=5)
    if not entries:
        return ""

    digest = await read_digest(instance, db)

    parts: list[str] = []
    for entry in entries:
        date_str = entry.created_at.strftime("%Y-%m-%d") if entry.created_at else "unknown"
        title = entry.title or "untitled"
        # Truncate individual entries to keep total under budget
        remaining = max_chars - sum(len(p) for p in parts) - len(title) - len(date_str) - 10
        if remaining <= 0:
            break
        body = entry.content[:remaining]
        parts.append(f"[{date_str} {title}]: {body}")

    if not parts:
        return ""

    # Add interests if available
    if digest and digest.interests:
        interests_str = ", ".join(digest.interests[:5])
        parts.append(f"[兴趣主题]: {interests_str}")

    return "\n".join(parts)


async def get_memory_status(
    instance: Instance, db: AsyncSession,
) -> dict:
    """Return memory system status for an instance."""
    entries = await read_memory_files(instance, db, limit=_MAX_LIST_ENTRIES)
    digest = await read_digest(instance, db)

    return {
        "instance_id": instance.id,
        "entry_count": len(entries),
        "last_consolidated_at": digest.last_dream_at if digest else None,
        "interests": digest.interests if digest else [],
        "digest_available": digest is not None,
        "proactive_enabled": getattr(instance, "proactive_enabled", False),
        "memory_read_only": getattr(instance, "memory_read_only", False),
    }


async def extract_and_save(
    instance: Instance,
    db: AsyncSession,
    *,
    conversation_text: str,
    source: str = "auto",
) -> str | None:
    """Extract key information from a conversation and save it as a memory file.

    This is a lightweight extraction — it saves the conversation snippet as-is
    for later LLM-based consolidation. Skipped for engines that keep their own
    memory (QwenPaw's ReMe auto_memory): two memory stores that don't know
    about each other are worse than one.

    Returns the file path on success, None on failure.
    """
    from app.services.runtime.registries.runtime_registry import spec_of

    if spec_of(instance.runtime).has_native_memory:
        return None

    if not conversation_text or not conversation_text.strip():
        return None

    # Truncate to a reasonable size to avoid bloating memory files
    text = conversation_text.strip()[:4000]

    ws_root = _workspace_root(instance)
    now = datetime.now(timezone.utc)
    date_dir = now.strftime("%Y-%m-%d")
    timestamp = now.strftime("%H%M%S")
    file_path = f"{ws_root}/{MEMORY_DIR}/{date_dir}/{timestamp}.md"

    title = "对话记忆"
    file_content = (
        f"---\n"
        f"title: {title}\n"
        f"created_at: {now.isoformat()}\n"
        f"source: {source}\n"
        f"---\n\n"
        f"{text}\n"
    )

    try:
        await write_memory_path(
            instance, db, path=file_path, content=file_content,
            actor="agent", source=source,
        )
        logger.info(
            "extract_and_save: wrote memory for instance %s (%d chars)",
            instance.id, len(text),
        )
        return file_path
    except ForbiddenError:
        # 只读实例不写自动提取的记忆。这条路径是后台自动触发的，不该把 403
        # 冒到调用方去中断一次正常对话 —— 它本来就是「尽力而为」的增强项。
        logger.info(
            "extract_and_save: memory is read-only for instance %s, skipped",
            instance.id,
        )
        return None
    except NFSMountError:
        logger.warning(
            "extract_and_save: cannot connect to instance %s", instance.id,
        )
        return None
    except Exception as e:
        logger.warning(
            "extract_and_save failed for instance %s: %s", instance.id, e,
        )
        return None
