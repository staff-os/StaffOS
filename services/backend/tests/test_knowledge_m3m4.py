"""Knowledge base M1–M4 tests: 检索参数、rerank、分段策略、分段编辑。"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models.knowledge import (
    KbDocumentStatus,
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
)
from app.models.user import User
from app.schemas.knowledge import (
    KnowledgeBaseCreate,
    KnowledgeChunkCreate,
    KnowledgeChunkUpdate,
)
from app.services.knowledge import chunker, document_service, embedding, kb_service, rerank
from app.services.knowledge.embedding import EmbeddingError
from app.services.knowledge.rerank import RerankError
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


async def _seed_user(db: AsyncSession, suffix: str) -> User:
    user = User(id=f"user-m34-{suffix}", name="M34 Tester", username=f"m34-tester-{suffix}")
    db.add(user)
    await db.commit()
    return user


async def _seed_ready_doc(
    db: AsyncSession, kb_id: str, user_id: str, suffix: str,
) -> KnowledgeDocument:
    doc = KnowledgeDocument(
        kb_id=kb_id, title=f"{suffix}.txt", source_uri=f"uri-{suffix}",
        content_hash=f"hash-{suffix}", mime_type="text/plain", size_bytes=10,
        status=KbDocumentStatus.ready.value, created_by=user_id,
    )
    db.add(doc)
    await db.flush()
    return doc


# ── M3: chunker 分段策略（纯单元，无 DB）──────────────

def test_chunk_naive_fixed_size_with_overlap():
    """naive 策略按定长滑窗切分，步长 = chunk_size - overlap。"""
    text = "x" * 600
    chunks = chunker.chunk(text, 200, parse_type="naive", chunk_overlap=40)
    # cursors: 0,160,320,480 → 4 块
    assert len(chunks) == 4
    assert all(cnt <= 200 for _o, _t, cnt in chunks)
    assert [o for o, _t, _c in chunks] == [0, 1, 2, 3]


def test_chunk_qa_splits_on_question_markers():
    """qa 策略按问题标记切分，每个问答对成块，前言单独成块。"""
    text = "前言说明\n\nQ: 问题一\nA: 答案一\nQ: 问题二\nA: 答案二"
    chunks = chunker.chunk(text, 500, parse_type="qa")
    assert len(chunks) == 3
    joined = [t for _o, t, _c in chunks]
    assert any("前言说明" in t for t in joined)
    assert any("问题二" in t and "答案二" in t for t in joined)


def test_chunk_qa_falls_back_to_general_without_markers():
    """qa 策略未识别到问题标记时回退 general。"""
    text = "这是一段没有问答标记的普通文本"
    chunks = chunker.chunk(text, 500, parse_type="qa")
    assert len(chunks) == 1


def test_parse_settings_defaults_and_clamp():
    """parse_settings 缺省返回默认值，越界值被收敛。"""
    assert chunker.parse_settings(None) == {
        "parse_type": "general", "chunk_size": 500, "chunk_overlap": 0,
    }
    assert chunker.parse_settings({"parse_type": "bogus"})["parse_type"] == "general"
    clamped = chunker.parse_settings({
        "parse_type": "qa", "chunk_size": 999999, "chunk_overlap": -5,
    })
    assert clamped["parse_type"] == "qa"
    assert clamped["chunk_size"] == 4000
    assert clamped["chunk_overlap"] == 0


# ── M3: KB 分段配置落库 ─────────────────────────────

async def test_create_kb_persists_parse_settings(require_test_db):
    """create_kb 把分段配置写入 settings。"""
    async with TestSessionLocal() as db:
        user = await _seed_user(db, "parse-persist")
        kb = await kb_service.create_kb(
            db, user,
            KnowledgeBaseCreate(name="ParseKB", parse_type="qa", chunk_size=300, chunk_overlap=20),
        )
        assert kb.parse_type == "qa"
        assert kb.chunk_size == 300
        assert kb.chunk_overlap == 20


# ── M1: 检索参数（阈值过滤、参数回显）──────────────

async def test_search_threshold_filters_low_scores(require_test_db, monkeypatch):
    """similarity_threshold 过高时低分片段被过滤。"""
    async def _no_embed(*args, **kwargs):
        raise EmbeddingError("no key")
    monkeypatch.setattr(embedding, "embed_query", _no_embed)

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "search-threshold")
        kb = await kb_service.create_kb(db, user, KnowledgeBaseCreate(name="ThreshKB"))
        doc = await _seed_ready_doc(db, kb.id, user.id, "thresh")
        db.add(KnowledgeChunk(
            document_id=doc.id, ordinal=0,
            text="alpha appears once in a long passage of unrelated filler text",
            char_count=60, embedding=None,
        ))
        await db.commit()

        # 关键词分是 0.5 + 0.5 * 覆盖率，归一在 [0.5, 1.0]，好让「有命中」和
        # 「无命中」之间有断层。单词查询全命中恒为 1.0，任何阈值都过滤不掉，
        # 所以这里用一个只命中一半的查询：覆盖率 0.5 → 0.75。
        loose = await document_service.search(db, kb.id, "alpha zulu", limit=10)
        assert loose.mode == "ilike"
        assert len(loose.hits) == 1
        assert loose.hits[0].keyword_score == pytest.approx(0.75)

        strict = await document_service.search(
            db, kb.id, "alpha zulu", limit=10, similarity_threshold=0.99,
        )
        assert strict.similarity_threshold == 0.99
        assert len(strict.hits) == 0


async def test_search_echoes_vector_weight(require_test_db, monkeypatch):
    """检索结果回显本次使用的 vector_weight。"""
    async def _no_embed(*args, **kwargs):
        raise EmbeddingError("no key")
    monkeypatch.setattr(embedding, "embed_query", _no_embed)

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "search-echo")
        kb = await kb_service.create_kb(db, user, KnowledgeBaseCreate(name="EchoKB"))
        result = await document_service.search(
            db, kb.id, "anything", limit=5, vector_weight=0.4,
        )
        assert result.vector_weight == 0.4


# ── M2: rerank 模型解析 ─────────────────────────────

async def test_find_rerank_model_resolves_active(require_test_db):
    """_find_rerank_model 命中组织 active 的 rerank 配置。"""
    from app.models.org_rerank_model import OrgRerankModel

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "rerank-find")
        db.add(OrgRerankModel(
            name="Jina", model="jina-reranker-v2",
            base_url="https://rr.example.com", api_key="sk-rr", created_by=user.id,
        ))
        await db.commit()
        cfg = await rerank._find_rerank_model(db, "Jina")
        assert cfg is not None
        assert cfg.model == "jina-reranker-v2"
        assert cfg.base_url == "https://rr.example.com"


async def test_rerank_raises_when_model_missing(require_test_db):
    """rerank 调用未配置的模型名时抛 RerankError。"""
    async with TestSessionLocal() as db:
        _user = await _seed_user(db, "rerank-missing")
        with pytest.raises(RerankError):
            await rerank.rerank(db, "no-such-model", "query", ["doc a"])


# ── M4: 分段增删改与启停 ────────────────────────────

async def test_create_chunk_appends_with_next_ordinal(require_test_db, monkeypatch):
    """create_chunk 追加到文档末尾，ordinal 为当前最大值 +1。"""
    async def _no_embed(*args, **kwargs):
        raise EmbeddingError("no key")
    monkeypatch.setattr(embedding, "embed_batch", _no_embed)

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "chunk-create")
        kb_info = await kb_service.create_kb(db, user, KnowledgeBaseCreate(name="ChunkKB"))
        kb = await db.get(KnowledgeBase, kb_info.id)
        doc = await _seed_ready_doc(db, kb.id, user.id, "cc")
        db.add(KnowledgeChunk(
            document_id=doc.id, ordinal=0, text="existing", char_count=8,
        ))
        await db.commit()

        info = await document_service.create_chunk(
            db, kb, doc.id, KnowledgeChunkCreate(text="manually added chunk"),
        )
        assert info.ordinal == 1
        assert info.enabled is True
        assert info.text == "manually added chunk"


async def test_update_chunk_text_and_enabled(require_test_db, monkeypatch):
    """update_chunk 可改文本（重新计字数）与启停状态。"""
    async def _no_embed(*args, **kwargs):
        raise EmbeddingError("no key")
    monkeypatch.setattr(embedding, "embed_batch", _no_embed)

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "chunk-update")
        kb_info = await kb_service.create_kb(db, user, KnowledgeBaseCreate(name="UpdKB"))
        kb = await db.get(KnowledgeBase, kb_info.id)
        doc = await _seed_ready_doc(db, kb.id, user.id, "cu")
        chunk = KnowledgeChunk(document_id=doc.id, ordinal=0, text="old", char_count=3)
        db.add(chunk)
        await db.commit()
        await db.refresh(chunk)

        edited = await document_service.update_chunk(
            db, kb, doc.id, chunk.id, KnowledgeChunkUpdate(text="brand new content"),
        )
        assert edited.text == "brand new content"
        assert edited.char_count == len("brand new content")

        disabled = await document_service.update_chunk(
            db, kb, doc.id, chunk.id, KnowledgeChunkUpdate(enabled=False),
        )
        assert disabled.enabled is False


async def test_delete_chunk_removes_row(require_test_db):
    """delete_chunk 物理删除分段。"""
    async with TestSessionLocal() as db:
        user = await _seed_user(db, "chunk-delete")
        kb_info = await kb_service.create_kb(db, user, KnowledgeBaseCreate(name="DelKB"))
        kb = await db.get(KnowledgeBase, kb_info.id)
        doc = await _seed_ready_doc(db, kb.id, user.id, "cd")
        chunk = KnowledgeChunk(document_id=doc.id, ordinal=0, text="bye", char_count=3)
        db.add(chunk)
        await db.commit()
        await db.refresh(chunk)

        await document_service.delete_chunk(db, doc.id, chunk.id)
        result = await document_service.list_document_chunks(db, doc.id)
        assert result.total == 0


async def test_disabled_chunk_excluded_from_search(require_test_db, monkeypatch):
    """被禁用的分段不参与检索召回。"""
    async def _no_embed(*args, **kwargs):
        raise EmbeddingError("no key")
    monkeypatch.setattr(embedding, "embed_query", _no_embed)

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "chunk-search")
        kb = await kb_service.create_kb(db, user, KnowledgeBaseCreate(name="EnKB"))
        doc = await _seed_ready_doc(db, kb.id, user.id, "cs")
        db.add_all([
            KnowledgeChunk(
                document_id=doc.id, ordinal=0,
                text="keyword target visible chunk", char_count=28, enabled=True,
            ),
            KnowledgeChunk(
                document_id=doc.id, ordinal=1,
                text="keyword target hidden chunk", char_count=27, enabled=False,
            ),
        ])
        await db.commit()

        result = await document_service.search(db, kb.id, "keyword target", limit=10)
        assert len(result.hits) == 1
        assert "visible" in result.hits[0].snippet
