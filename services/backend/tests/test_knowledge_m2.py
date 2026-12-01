"""Knowledge base M2 tests: embedding fallback, hybrid search, async ingest, KB prompt injection."""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.models.user import User
from app.schemas.knowledge import KnowledgeBaseCreate
from app.services.knowledge import document_service, embedding, kb_service
from app.services.knowledge.embedding import EmbeddingError
from tests.conftest import TEST_DATABASE_URL  # 受 TEST_DATABASE_URL 环境变量覆盖

engine = create_async_engine(TEST_DATABASE_URL, echo=False)
TestSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture
async def require_test_db():
    try:
        async with engine.connect():
            yield
    except Exception:
        pytest.skip("PostgreSQL test database is not available")


async def _seed_user(
    db: AsyncSession, suffix: str,
) -> User:
    user = User(id=f"user-m2-{suffix}", name="M2 Tester", username=f"m2-tester-{suffix}")
    db.add(user)
    await db.commit()
    return user


# ── Embedding fallback ──────────────────────────────

async def test_search_falls_back_to_ilike_when_no_llm_key(require_test_db, monkeypatch):
    """没配 LLM key 时 search 自动降级到 ILIKE，不抛异常。"""
    # 模拟 embedding.embed_query 抛 EmbeddingError
    async def _no_key(*args, **kwargs):
        raise EmbeddingError("当前组织未配置任何 LLM key，无法生成 embedding")
    monkeypatch.setattr(embedding, "embed_query", _no_key)

    async def _no_upload(*args, **kwargs):
        return None
    from app.services import storage_service
    monkeypatch.setattr(storage_service, "upload_raw", _no_upload)
    monkeypatch.setattr(
        storage_service, "download_raw",
        lambda key: __import__("asyncio").sleep(0, b"hello world for ilike search"),
    )

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "ilike-fallback")
        kb = await kb_service.create_kb(
            db, user, KnowledgeBaseCreate(name="Fallback"),
        )

        # 不走 upload_document（依赖太多）；直接插一个文档 + 一段 chunk 用于搜索
        from app.models.knowledge import (
            KbDocumentStatus,
            KnowledgeChunk,
            KnowledgeDocument,
        )

        doc = KnowledgeDocument(
            kb_id=kb.id, title="t.txt", source_uri="x", content_hash="h1",
            mime_type="text/plain", size_bytes=10,
            status=KbDocumentStatus.ready.value, created_by=user.id,
        )
        db.add(doc)
        await db.flush()
        db.add(KnowledgeChunk(
            document_id=doc.id, ordinal=0,
            text="hello world for ilike search", char_count=28, embedding=None,
        ))
        await db.commit()

        result = await document_service.search(db, kb.id, "ilike", limit=10)
        assert result.mode == "ilike"
        assert len(result.hits) >= 1
        assert result.hits[0].keyword_hit is True
        assert result.hits[0].cosine_sim is None


# ── Async ingest 状态机 ────────────────────────────

async def test_upload_returns_immediately_with_processing(require_test_db, monkeypatch):
    """upload_document 同步部分立即返回 status=processing，HTTP 不阻塞。"""
    captured: dict[str, int] = {"schedule_calls": 0}

    async def _fake_upload(key, data):
        return None
    from app.services import storage_service
    monkeypatch.setattr(storage_service, "upload_raw", _fake_upload)

    # 阻断后台调度，专测同步返回行为
    def _capture_schedule(coro):
        captured["schedule_calls"] += 1
        coro.close()
        return None
    from app.services.knowledge import ingest_worker
    monkeypatch.setattr(ingest_worker, "schedule_ingest", _capture_schedule)

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "async-immediate")
        kb = await kb_service.create_kb(
            db, user, KnowledgeBaseCreate(name="Async"),
        )
        info = await document_service.upload_document(
            db, kb.id, user.id,
            filename="note.md", mime_type="text/markdown",
            content=b"# heading\n\nsome body content",
        )
        assert info.status == "processing"
        assert info.chunk_count == 0  # async worker 未真跑
        assert captured["schedule_calls"] == 1


# ── per-KB embedding 模型配置 ───────────────────────

async def test_create_kb_persists_embedding_model(require_test_db):
    """create_kb 落库 embedding_model / embedding_dim。"""
    async with TestSessionLocal() as db:
        user = await _seed_user(db, "kb-emb-model")
        kb = await kb_service.create_kb(
            db, user,
            KnowledgeBaseCreate(
                name="EmbKB", embedding_model="BAAI/bge-m3", embedding_dim=1024,
            ),
        )
        assert kb.embedding_model == "BAAI/bge-m3"
        assert kb.embedding_dim == 1024


async def test_resolve_without_model_falls_back_to_builtin(require_test_db):
    """未指定模型时走内置模型（ONNX 权重在用 ONNX，否则哈希袋），不依赖任何 LLM key / embedding 配置。"""
    from app.services.knowledge import local_embedding

    async with TestSessionLocal() as db:
        _user = await _seed_user(db, "resolve-builtin")
        resolved = await embedding._resolve(db, None, None)
        assert resolved is not None
        assert resolved.is_builtin is True
        assert resolved.model == local_embedding.default_model().name


async def test_resolve_returns_none_for_unknown_model_without_config(require_test_db):
    """指定了不认识的模型名，且系统无 embedding 配置、无 LLM key 时，解析返回 None。"""
    async with TestSessionLocal() as db:
        _user = await _seed_user(db, "resolve-none")
        resolved = await embedding._resolve(db, "no-such-embedding-model", None)
        assert resolved is None


async def test_resolve_uses_org_embedding_model_config(require_test_db):
    """embed 解析优先命中 org_embedding_models 配置。"""
    from app.models.org_embedding_model import OrgEmbeddingModel

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "resolve-emb")
        db.add(OrgEmbeddingModel(
            name="BGE", model="BAAI/bge-m3",
            base_url="https://emb.example.com", api_key="sk-emb",
            dimension=1024, created_by=user.id,
        ))
        await db.commit()

        resolved = await embedding._resolve(db, "BAAI/bge-m3", None)
        assert resolved is not None
        assert resolved.base_url == "https://emb.example.com"
        assert resolved.api_key == "sk-emb"
        assert resolved.model == "BAAI/bge-m3"
        assert resolved.dimensions == 1024


async def test_resolve_falls_back_to_org_llm_key(require_test_db):
    """未命中 embedding 配置时回退到 OrgLlmKey，模型名沿用传入值。"""
    from app.models.org_llm_key import OrgLlmKey

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "resolve-fallback")
        db.add(OrgLlmKey(
            provider="openai", api_key="sk-llm",
            base_url="https://api.openai.com", created_by=user.id,
        ))
        await db.commit()

        resolved = await embedding._resolve(db, "some-unknown-model", None)
        assert resolved is not None
        assert resolved.api_key == "sk-llm"
        assert resolved.model == "some-unknown-model"


async def test_has_remote_model_true_with_embedding_model(require_test_db):
    """只配 embedding 模型（没有 LLM key）也算「配了远端模型」。

    原先叫 is_available，问的是「嵌入能力可不可用」。有了内置兜底之后那个问题恒为
    真，真正还值得问的是「配没配一个像样的模型」—— 内置的只做词面匹配。
    """
    from app.models.org_embedding_model import OrgEmbeddingModel

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "avail-emb")
        db.add(OrgEmbeddingModel(
            name="E", model="m", api_key="k", created_by=user.id,
        ))
        await db.commit()
        assert await embedding.has_remote_model(db) is True


# ── KB prompt 注入 ─────────────────────────────────

def test_build_context_prompt_injects_kbs():
    """build_context_prompt 提供 available_kbs 时，prompt 包含「企业知识库」段。"""
    from app.services.workspace_message_service import build_context_prompt

    prompt = build_context_prompt(
        workspace_name="测试办公室",
        agent_display_name="alice",
        current_instance_id="inst-1",
        members=[{"type": "agent", "name": "alice"}],
        recent_messages=[],
        available_kbs=[
            {"id": "kb-1", "name": "Runbooks", "description": "oncall", "document_count": 5},
            {"id": "kb-2", "name": "FAQ", "description": "", "document_count": 0},
        ],
    )
    assert "企业知识库" in prompt
    assert "kb-1" in prompt and "Runbooks" in prompt
    assert "kb-2" in prompt
    assert "staffos_knowledge" in prompt


def test_build_context_prompt_truncates_at_20_kbs():
    from app.services.workspace_message_service import build_context_prompt

    kbs = [
        {"id": f"kb-{i}", "name": f"KB{i}", "description": "", "document_count": 0}
        for i in range(25)
    ]
    prompt = build_context_prompt(
        workspace_name="X", agent_display_name="a", current_instance_id="i",
        members=[], recent_messages=[], available_kbs=kbs,
    )
    assert "kb-0" in prompt
    assert "kb-19" in prompt
    assert "kb-24" not in prompt  # 截断
    assert "仅显示前 20" in prompt


def test_build_context_prompt_no_kbs_keeps_compatibility():
    """available_kbs=None 时不渲染 KB 段，保持 M1 行为。"""
    from app.services.workspace_message_service import build_context_prompt

    prompt = build_context_prompt(
        workspace_name="X", agent_display_name="a", current_instance_id="i",
        members=[], recent_messages=[],
    )
    assert "企业知识库" not in prompt
