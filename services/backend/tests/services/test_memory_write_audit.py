"""记忆写入的审计行与只读闸。

与 ``test_memory_service.py`` 的分工：那边用 MagicMock 的 db 验读写行为，这里要
真的把审计行落进库，所以用 ``db_session``。
"""

from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenError
from app.models.instance import Instance
from app.models.memory_write_record import MemoryWriteRecord
from app.services.memory_service import (
    REDACTED_MARKER,
    ensure_memory_writable,
    extract_and_save,
    redact_memory,
    write_memory,
    write_memory_path,
)


class FakeFS:
    def __init__(self) -> None:
        self.written: dict[str, str] = {}

    async def write_text(self, path: str, content: str) -> None:
        self.written[path] = content


def _patch_remote_fs(fs: FakeFS):
    class _CM:
        async def __aenter__(self):
            return fs

        async def __aexit__(self, *args):
            pass

    return patch("app.services.memory_service.remote_fs", return_value=_CM())


async def _records(db: AsyncSession, instance_id: str) -> list[MemoryWriteRecord]:
    return list((await db.execute(
        select(MemoryWriteRecord)
        .where(MemoryWriteRecord.instance_id == instance_id)
        .order_by(MemoryWriteRecord.created_at.asc())
    )).scalars().all())


# ── 只读闸 ──────────────────────────────────────────────────

def test_writable_by_default(test_instance_fixture: Instance):
    ensure_memory_writable(test_instance_fixture)


def test_read_only_blocks(test_instance_fixture: Instance):
    test_instance_fixture.memory_read_only = True
    with pytest.raises(ForbiddenError) as exc:
        ensure_memory_writable(test_instance_fixture)
    assert exc.value.status_code == 403
    assert exc.value.message_key == "errors.memory.read_only"


async def test_read_only_stops_the_write_before_it_touches_the_fs(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """拦在写之前，不是写完再回滚 —— 记忆是 Pod 里的裸文件，回滚不了。"""
    test_instance_fixture.memory_read_only = True
    fs = FakeFS()

    with _patch_remote_fs(fs), pytest.raises(ForbiddenError):
        await write_memory_path(
            test_instance_fixture, db_session,
            path="ws/memory/x.md", content="不该写进去",
            actor="user-1", source="api",
        )

    assert fs.written == {}
    assert await _records(db_session, test_instance_fixture.id) == []


async def test_auto_extraction_skips_silently_on_read_only(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """自动提取是尽力而为的增强项，不该把 403 冒上去中断一次正常对话。"""
    test_instance_fixture.memory_read_only = True
    test_instance_fixture.runtime = "openclaw"

    with _patch_remote_fs(FakeFS()):
        result = await extract_and_save(
            test_instance_fixture, db_session, conversation_text="一些对话",
        )

    assert result is None


# ── 审计行 ──────────────────────────────────────────────────

async def test_write_produces_one_record(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    fs = FakeFS()
    with _patch_remote_fs(fs):
        await write_memory_path(
            test_instance_fixture, db_session,
            path="ws/memory/a.md", content="记住这件事",
            actor="user-9", source="api",
        )

    rows = await _records(db_session, test_instance_fixture.id)
    assert len(rows) == 1
    assert rows[0].path == "ws/memory/a.md"
    assert rows[0].action == "write"
    assert rows[0].actor == "user-9"
    assert rows[0].source == "api"
    assert rows[0].size == len("记住这件事".encode())


async def test_record_stores_hash_not_content(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """记忆可能含敏感信息，复制进数据库等于又多一份要保护的副本。"""
    secret = "银行卡号 6222-0000-1111-2222"
    with _patch_remote_fs(FakeFS()):
        await write_memory_path(
            test_instance_fixture, db_session,
            path="ws/memory/s.md", content=secret,
            actor="user-1", source="manual",
        )

    rows = await _records(db_session, test_instance_fixture.id)
    blob = " ".join(str(getattr(rows[0], c)) for c in (
        "path", "action", "content_hash", "actor", "source",
    ))
    assert "6222" not in blob
    assert len(rows[0].content_hash) == 64


async def test_same_content_hashes_the_same(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """hash 要能回答「这次改动到底变了没有」。"""
    with _patch_remote_fs(FakeFS()):
        await write_memory_path(
            test_instance_fixture, db_session, path="ws/memory/a.md",
            content="一样的内容", actor="u", source="api",
        )
        await write_memory_path(
            test_instance_fixture, db_session, path="ws/memory/a.md",
            content="一样的内容", actor="u", source="api",
        )
        await write_memory_path(
            test_instance_fixture, db_session, path="ws/memory/a.md",
            content="不一样了", actor="u", source="api",
        )

    rows = await _records(db_session, test_instance_fixture.id)
    assert len(rows) == 3
    assert rows[0].content_hash == rows[1].content_hash
    assert rows[2].content_hash != rows[0].content_hash


async def test_write_memory_goes_through_the_funnel(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """``write_memory`` 是三条写路径之一，也得留痕。"""
    with _patch_remote_fs(FakeFS()):
        await write_memory(
            test_instance_fixture, db_session,
            content="内容", title="标题", actor="user-3",
        )

    rows = await _records(db_session, test_instance_fixture.id)
    assert len(rows) == 1
    assert rows[0].actor == "user-3"
    assert rows[0].source == "manual"


async def test_extract_and_save_records_the_agent_as_actor(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    test_instance_fixture.runtime = "openclaw"
    with _patch_remote_fs(FakeFS()):
        await extract_and_save(
            test_instance_fixture, db_session, conversation_text="一段对话",
        )

    rows = await _records(db_session, test_instance_fixture.id)
    assert len(rows) == 1
    assert rows[0].actor == "agent"
    assert rows[0].source == "auto"


# ── redact ──────────────────────────────────────────────────

async def test_redact_replaces_content_and_keeps_the_trail(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """删掉文件的话「这里曾经有过什么」也一起没了，而那正是事后要查的。"""
    fs = FakeFS()
    with _patch_remote_fs(fs):
        await write_memory_path(
            test_instance_fixture, db_session, path="ws/memory/a.md",
            content="要被抹掉的敏感内容", actor="u", source="api",
        )
        await redact_memory(
            test_instance_fixture, db_session, path="ws/memory/a.md", actor="user-7",
        )

    assert REDACTED_MARKER in fs.written["ws/memory/a.md"]
    assert "敏感内容" not in fs.written["ws/memory/a.md"]

    rows = await _records(db_session, test_instance_fixture.id)
    assert [r.action for r in rows] == ["write", "redact"]
    assert rows[1].actor == "user-7"


async def test_redact_works_on_read_only_instances(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """只读拦的是往里写新东西；抹掉已有的敏感内容是相反方向，拦它没道理。"""
    test_instance_fixture.memory_read_only = True
    fs = FakeFS()

    with _patch_remote_fs(fs):
        await redact_memory(
            test_instance_fixture, db_session, path="ws/memory/a.md", actor="u",
        )

    assert REDACTED_MARKER in fs.written["ws/memory/a.md"]
    rows = await _records(db_session, test_instance_fixture.id)
    assert [r.action for r in rows] == ["redact"]


# ── 审计失败不连累写入 ──────────────────────────────────────

async def test_audit_failure_does_not_break_the_write(
    test_instance_fixture: Instance,
):
    """记不上审计是遗憾，但用户要做的那件事不该因此失败。"""

    class _BrokenDB:
        def add(self, _obj):
            raise RuntimeError("db exploded")

    fs = FakeFS()
    with _patch_remote_fs(fs):
        await write_memory_path(
            test_instance_fixture, _BrokenDB(),
            path="ws/memory/b.md", content="照样写进去",
            actor="u", source="api",
        )

    assert fs.written["ws/memory/b.md"] == "照样写进去"
