"""Knowledge base unit + service-level tests."""

from __future__ import annotations

import io

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.core.exceptions import BadRequestError, ConflictError, ForbiddenError
from app.models.knowledge import KnowledgeDocument
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_member import WorkspaceMember
from app.schemas.knowledge import KnowledgeBaseCreate, KnowledgeBaseUpdate
from app.services.knowledge import chunker, document_service, kb_service, text_extractor
from tests.conftest import TEST_DATABASE_URL  # 受 TEST_DATABASE_URL 环境变量覆盖

# NullPool：conftest 的 setup_db 每个用例都 DROP/CREATE SCHEMA 重建 vector 扩展，
# 复用的连接会带着旧的 vector 类型 OID，写 embedding 列时报 cache lookup failed。
engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
TestSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture
async def require_test_db():
    try:
        async with engine.connect():
            yield
    except Exception:
        pytest.skip("PostgreSQL test database is not available")


async def _seed_user(
    db: AsyncSession, suffix: str, *, role: str = "user",
) -> User:
    user = User(
        id=f"user-{suffix}", name="Tester", username=f"tester-{suffix}", role=role,
    )
    db.add(user)
    await db.commit()
    return user


async def _seed_workspace(
    db: AsyncSession, user_id: str, suffix: str,
) -> Workspace:
    ws = Workspace(
        id=f"ws-{suffix}", name=f"Desk {suffix}",
        description="", color="#111111", icon="bot", created_by=user_id,
    )
    db.add(ws)
    await db.flush()
    db.add(WorkspaceMember(
        workspace_id=ws.id, user_id=user_id, is_admin=True, permissions=[],
    ))
    await db.commit()
    return ws


# ── Chunker (pure unit, no DB) ─────────────────────────

def test_chunker_empty_returns_empty():
    assert chunker.chunk("") == []
    assert chunker.chunk("   \n\n  ") == []


def test_chunker_splits_paragraphs():
    text = "para one\n\npara two\n\npara three"
    chunks = chunker.chunk(text, max_chars=200)
    assert len(chunks) == 1
    ord_, txt, cnt = chunks[0]
    assert ord_ == 0
    assert "para one" in txt and "para three" in txt
    assert cnt == len(txt)


def test_chunker_force_split_long_paragraph():
    long = "x" * 1500
    chunks = chunker.chunk(long, max_chars=500)
    assert len(chunks) >= 3
    for _, txt, cnt in chunks:
        assert cnt <= 500
        assert cnt == len(txt)


def test_chunker_ordinals_are_monotonic():
    text = "\n\n".join(["seg " + str(i) * 200 for i in range(5)])
    chunks = chunker.chunk(text, max_chars=300)
    ordinals = [c[0] for c in chunks]
    assert ordinals == sorted(ordinals)
    assert ordinals == list(range(len(chunks)))


# ── Text extractor (pure unit, no DB) ──────────────────

def test_extract_plain_text_markdown():
    out = text_extractor.extract("text/markdown", "a.md", b"# title\n\nbody")
    assert "title" in out and "body" in out


def test_extract_json_pretty_prints():
    raw = b'{"x":1,"y":[1,2,3]}'
    out = text_extractor.extract("application/json", "a.json", raw)
    assert '"x": 1' in out
    assert '"y"' in out


def test_extract_html_strips_tags_and_scripts():
    raw = b"<html><body>hello<script>bad</script><p>world</p></body></html>"
    out = text_extractor.extract("text/html", "a.html", raw)
    assert "hello" in out and "world" in out
    assert "bad" not in out


def test_extract_unsupported_mime_raises():
    with pytest.raises(BadRequestError):
        text_extractor.extract("application/x-msdownload", "a.exe", b"\x4d\x5a")


def test_normalize_mime_falls_back_to_extension():
    assert text_extractor.normalize_mime("application/octet-stream", "a.md") == "text/markdown"
    assert text_extractor.normalize_mime(None, "a.PDF") == "application/pdf"


def test_extract_docx_when_lib_available():
    try:
        import docx
    except ImportError:
        pytest.skip("python-docx not installed")
    doc = docx.Document()
    doc.add_paragraph("hello docx")
    doc.add_paragraph("second line")
    buf = io.BytesIO()
    doc.save(buf)
    out = text_extractor.extract(
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "x.docx", buf.getvalue(),
    )
    assert "hello docx" in out
    assert "second line" in out


# ── KB CRUD service (DB required) ──────────────────────

async def test_create_private_kb_visible_to_owner_only(require_test_db):
    async with TestSessionLocal() as db:
        owner = await _seed_user(db, "priv")
        other = await _seed_user(db, "priv-other")
        await db.commit()

        kb = await kb_service.create_kb(
            db, owner,
            KnowledgeBaseCreate(name="Runbooks", visibility="private"),
        )
        assert kb.visibility == "private"
        assert kb.workspace_ids == []
        assert kb.can_write is True

        items_owner = await kb_service.list_kbs(db, owner)
        assert any(i.id == kb.id for i in items_owner)

        items_other = await kb_service.list_kbs(db, other)
        assert all(i.id != kb.id for i in items_other)


async def test_global_kb_visible_to_org_members(require_test_db):
    async with TestSessionLocal() as db:
        owner = await _seed_user(db, "glob")
        peer = await _seed_user(db, "glob-peer")
        await db.commit()

        kb = await kb_service.create_kb(
            db, owner,
            KnowledgeBaseCreate(name="Shared", visibility="global"),
        )
        items = await kb_service.list_kbs(db, peer)
        assert any(i.id == kb.id and i.can_write is False for i in items)


async def test_workspaces_kb_requires_at_least_one_workspace(require_test_db):
    async with TestSessionLocal() as db:
        owner = await _seed_user(db, "wsreq")
        with pytest.raises(BadRequestError):
            await kb_service.create_kb(
                db, owner,
                KnowledgeBaseCreate(name="X", visibility="workspaces", workspace_ids=[]),
            )


async def test_workspaces_kb_membership_grants_read(require_test_db):
    async with TestSessionLocal() as db:
        owner = await _seed_user(db, "wsmem")
        member = await _seed_user(db, "wsmem-m")
        await db.commit()
        ws = await _seed_workspace(db, owner.id, "wsmem")
        # member 加入 workspace
        db.add(WorkspaceMember(
            workspace_id=ws.id, user_id=member.id, is_admin=False,
            permissions=[],
        ))
        await db.commit()

        kb = await kb_service.create_kb(
            db, owner,
            KnowledgeBaseCreate(
                name="WSBook", visibility="workspaces", workspace_ids=[ws.id],
            ),
        )
        # owner 写权限 + member 读权限
        items_member = await kb_service.list_kbs(db, member)
        assert any(i.id == kb.id and i.can_write is False for i in items_member)

        # 非 workspace 成员看不到
        outsider = await _seed_user(db, "wsmem-out")
        await db.commit()
        items_outsider = await kb_service.list_kbs(db, outsider)
        assert all(i.id != kb.id for i in items_outsider)


async def test_update_kb_switch_visibility_clears_links(require_test_db):
    async with TestSessionLocal() as db:
        owner = await _seed_user(db, "switch")
        ws = await _seed_workspace(db, owner.id, "switch")
        kb = await kb_service.create_kb(
            db, owner,
            KnowledgeBaseCreate(
                name="SwitchKB", visibility="workspaces", workspace_ids=[ws.id],
            ),
        )
        assert kb.workspace_ids == [ws.id]

        updated = await kb_service.update_kb(
            db, kb.id, owner,
            KnowledgeBaseUpdate(visibility="private"),
        )
        assert updated.visibility == "private"
        assert updated.workspace_ids == []


async def test_non_owner_cannot_write_private_kb(require_test_db):
    async with TestSessionLocal() as db:
        owner = await _seed_user(db, "nowrite")
        peer = await _seed_user(db, "nowrite-p")
        await db.commit()

        kb = await kb_service.create_kb(
            db, owner,
            KnowledgeBaseCreate(name="Secret", visibility="private"),
        )
        with pytest.raises(ForbiddenError):
            await kb_service.update_kb(
                db, kb.id, peer, KnowledgeBaseUpdate(name="hacked"),
            )


async def test_duplicate_name_per_owner_conflicts(require_test_db):
    async with TestSessionLocal() as db:
        owner = await _seed_user(db, "dup")
        await kb_service.create_kb(
            db, owner, KnowledgeBaseCreate(name="Dup"),
        )
        with pytest.raises(ConflictError):
            await kb_service.create_kb(
                db, owner, KnowledgeBaseCreate(name="Dup"),
            )


# ── Document upload + search (DB required) ─────────────

@pytest.fixture
def fake_object_storage(monkeypatch):
    """把对象存储换成内存字典，并让入库 worker 由用例显式驱动。

    upload_document 只落库 + schedule_ingest，抽文本 / 切片 / 嵌入都在后台协程里，
    所以断言 ready 之前必须自己 await 一次 ingest_document。
    """
    from app.services import storage_service
    from app.services.knowledge import ingest_worker

    stored: dict[str, bytes] = {}

    async def _fake_upload(key, data):
        stored[key] = data

    async def _fake_download(key):
        return stored[key]

    monkeypatch.setattr(storage_service, "upload_raw", _fake_upload)
    monkeypatch.setattr(storage_service, "download_raw", _fake_download)
    # 不让上传接口自己起后台任务，避免与用例里显式的那次 ingest 抢同一份文档
    monkeypatch.setattr(ingest_worker, "schedule_ingest", lambda coro: coro.close())
    return stored


async def _reload_document(db: AsyncSession, doc_id: str) -> KnowledgeDocument:
    await db.commit()  # 丢掉本 Session 的旧快照，读 worker 写进去的最新状态
    return (await db.execute(
        select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id)
    )).scalar_one()


async def test_upload_text_document_and_search(require_test_db, fake_object_storage):
    from app.services.knowledge import ingest_worker

    async with TestSessionLocal() as db:
        owner = await _seed_user(db, "doc")
        kb = await kb_service.create_kb(
            db, owner, KnowledgeBaseCreate(name="Docs"),
        )
        body = "alpha beta gamma.\n\nthe quick brown fox jumps over.\n\nalpha again."
        doc = await document_service.upload_document(
            db, kb.id, owner.id,
            filename="note.md", mime_type="text/markdown",
            content=body.encode("utf-8"),
        )
        # 上传是同步落库 + 异步入库，返回时还没切片
        assert doc.status == "processing"

        await ingest_worker.ingest_document(doc.id)

        row = await _reload_document(db, doc.id)
        assert row.status == "ready"
        assert row.total_chunks >= 1

        result = await document_service.search(db, kb.id, "alpha", limit=10)
        assert result.query == "alpha"
        assert len(result.hits) >= 1
        assert all("alpha" in h.snippet.lower() for h in result.hits)


async def test_upload_unsupported_mime_marks_document_failed(
    require_test_db, fake_object_storage,
):
    """不支持的 MIME 在入库阶段才暴露：文档落 failed，而不是上传就报错。"""
    from app.services.knowledge import ingest_worker

    async with TestSessionLocal() as db:
        owner = await _seed_user(db, "unsupp")
        kb = await kb_service.create_kb(
            db, owner, KnowledgeBaseCreate(name="Mix"),
        )
        doc = await document_service.upload_document(
            db, kb.id, owner.id,
            filename="binary.exe", mime_type="application/x-msdownload",
            content=b"\x4d\x5a\x00",
        )

        await ingest_worker.ingest_document(doc.id)

        row = await _reload_document(db, doc.id)
        assert row.status == "failed"
        assert "不支持的文件类型" in (row.error_message or "")


async def test_upload_idempotent_on_same_hash(require_test_db, monkeypatch):
    from app.services import storage_service

    async def _fake_upload(key, data):
        return None
    monkeypatch.setattr(storage_service, "upload_raw", _fake_upload)

    async with TestSessionLocal() as db:
        owner = await _seed_user(db, "idem")
        kb = await kb_service.create_kb(
            db, owner, KnowledgeBaseCreate(name="Idem"),
        )
        body = b"# Same content\n\nbody\n"
        first = await document_service.upload_document(
            db, kb.id, owner.id, filename="a.md",
            mime_type="text/markdown", content=body,
        )
        second = await document_service.upload_document(
            db, kb.id, owner.id, filename="b.md",
            mime_type="text/markdown", content=body,
        )
        assert first.id == second.id
