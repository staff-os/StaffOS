"""外部知识库（Dify 规范）单元 + 服务级测试。

覆盖：外部 API 连接 CRUD / 权限 / 引用守卫、外部 KB 创建与更新守卫、
external_retrieval 的 HTTP 调用（httpx.MockTransport）、search 端点分流。
"""

from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from app.core.security import decrypt_sensitive, encrypt_sensitive
from app.models.knowledge import ExternalKnowledgeApi, KnowledgeBase
from app.models.user import User
from app.schemas.knowledge import (
    ExternalKnowledgeApiCreate,
    ExternalKnowledgeApiUpdate,
    KnowledgeBaseCreate,
    KnowledgeBaseUpdate,
    RetrievalConfig,
)
from app.services.knowledge import (
    document_service,
    external_api_service,
    external_retrieval,
    kb_service,
)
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
    db: AsyncSession, suffix: str, *, role: str = "user",
) -> User:
    user = User(
        id=f"user-{suffix}", name="Tester", username=f"tester-{suffix}", role=role,
    )
    db.add(user)
    await db.commit()
    return user


async def _seed_api(
    db: AsyncSession, user: User, suffix: str,
) -> str:
    info = await external_api_service.create_api(
        db, user,
        ExternalKnowledgeApiCreate(
            name=f"conn-{suffix}",
            endpoint=f"https://rag-{suffix}.example.com/api",
            api_key="test-one",
        ),
    )
    return info.id


def _make_api_entity(endpoint: str = "https://rag.example.com") -> ExternalKnowledgeApi:
    """构造不落库的 API 实体，供 retrieve 纯 HTTP 单测使用。"""
    return ExternalKnowledgeApi(
        id="api-x",
        name="conn",
        endpoint=endpoint,
        api_key_encrypted=encrypt_sensitive("sk-plain-key"),
        created_by="user-x",
    )


@pytest.fixture
def install_transport(monkeypatch):
    def _install(handler):
        def _make_client(timeout: float = 0.0) -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(external_retrieval, "_make_client", _make_client)
    return _install


# ── external_api_service（DB required）─────────────────

async def test_create_api_encrypts_and_masks(require_test_db):
    async with TestSessionLocal() as db:
        user = await _seed_user(db, "enc")
        info = await external_api_service.create_api(
            db, user,
            ExternalKnowledgeApiCreate(
                name="dify", endpoint="https://kb.example.com/", api_key="test-two",
            ),
        )
        # endpoint 尾部 / 被 strip
        assert info.endpoint == "https://kb.example.com"
        # 脱敏：保留首尾 4 位
        assert info.api_key_masked == "sk-a****3456"
        assert info.can_write is True
        # 落库为密文且可还原
        row = (
            await db.execute(
                select(ExternalKnowledgeApi).where(ExternalKnowledgeApi.id == info.id)
            )
        ).scalar_one()
        assert row.api_key_encrypted != "test-two"
        assert decrypt_sensitive(row.api_key_encrypted) == "test-two"


async def test_create_api_duplicate_name_conflict(require_test_db):
    async with TestSessionLocal() as db:
        user = await _seed_user(db, "dup")
        data = ExternalKnowledgeApiCreate(
            name="same", endpoint="https://a.example.com", api_key="k1",
        )
        first = await external_api_service.create_api(db, user, data)
        with pytest.raises(ConflictError):
            await external_api_service.create_api(db, user, data)
        # 冲突分支里的 rollback 会把同 Session 的对象全部置为 expired，
        # AsyncSession 不支持隐式补载，继续用之前得先显式刷一次。
        await db.refresh(user)
        # 软删后可复建同名
        await external_api_service.delete_api(db, first.id, user)
        again = await external_api_service.create_api(db, user, data)
        assert again.id != first.id


async def test_create_api_invalid_endpoint(require_test_db):
    async with TestSessionLocal() as db:
        user = await _seed_user(db, "badep")
        with pytest.raises(BadRequestError):
            await external_api_service.create_api(
                db, user,
                ExternalKnowledgeApiCreate(
                    name="x", endpoint="ftp://a.example.com", api_key="k",
                ),
            )


async def test_update_api_key_keep_semantics(require_test_db):
    async with TestSessionLocal() as db:
        user = await _seed_user(db, "keep")
        api_id = await _seed_api(db, user, "keep")
        row = (
            await db.execute(
                select(ExternalKnowledgeApi).where(ExternalKnowledgeApi.id == api_id)
            )
        ).scalar_one()
        old_cipher = row.api_key_encrypted

        # 不带 api_key（None）→ 保留
        await external_api_service.update_api(
            db, api_id, user,
            ExternalKnowledgeApiUpdate(name="renamed"),
        )
        await db.refresh(row)
        assert row.api_key_encrypted == old_cipher
        assert row.name == "renamed"

        # 空串 → 也保留（后端兜底）
        await external_api_service.update_api(
            db, api_id, user,
            ExternalKnowledgeApiUpdate(api_key=""),
        )
        await db.refresh(row)
        assert row.api_key_encrypted == old_cipher

        # 新 key → 替换
        await external_api_service.update_api(
            db, api_id, user,
            ExternalKnowledgeApiUpdate(api_key="sk-new-key"),
        )
        await db.refresh(row)
        assert row.api_key_encrypted != old_cipher
        assert decrypt_sensitive(row.api_key_encrypted) == "sk-new-key"


async def test_update_api_forbidden_for_non_creator_member(require_test_db):
    async with TestSessionLocal() as db:
        creator = await _seed_user(db, "perm")
        member = await _seed_user(db, "perm-m")
        # 去组织维度后管理员身份看 User.role / is_super_admin，不再看 OrgMembership。
        admin = await _seed_user(db, "perm-a", role="admin")
        await db.commit()
        api_id = await _seed_api(db, creator, "perm")

        with pytest.raises(ForbiddenError):
            await external_api_service.update_api(
                db, api_id, member,
                ExternalKnowledgeApiUpdate(name="hacked"),
            )
        # 平台管理员放行
        info = await external_api_service.update_api(
            db, api_id, admin,
            ExternalKnowledgeApiUpdate(name="by-admin"),
        )
        assert info.name == "by-admin"


async def test_delete_api_blocked_when_referenced(require_test_db):
    async with TestSessionLocal() as db:
        user = await _seed_user(db, "ref")
        api_id = await _seed_api(db, user, "ref")
        kb = await kb_service.create_kb(
            db, user,
            KnowledgeBaseCreate(
                name="ExtKB", provider="external",
                external_api_id=api_id, external_knowledge_id="ds-1",
            ),
        )
        with pytest.raises(ConflictError):
            await external_api_service.delete_api(db, api_id, user)
        # KB 软删后可删
        await kb_service.delete_kb(db, kb.id, user)
        await external_api_service.delete_api(db, api_id, user)
        with pytest.raises(NotFoundError):
            await external_api_service.get_api(db, api_id, user)


# ── kb_service 外部 KB（DB required）────────────────────

async def test_create_external_kb_success(require_test_db):
    async with TestSessionLocal() as db:
        user = await _seed_user(db, "extkb")
        api_id = await _seed_api(db, user, "extkb")
        kb = await kb_service.create_kb(
            db, user,
            KnowledgeBaseCreate(
                name="ExtKB", provider="external",
                external_api_id=api_id, external_knowledge_id="  ds-42  ",
                embedding_model="ignored-model", embedding_dim=768,
            ),
        )
        assert kb.provider == "external"
        assert kb.external_api_id == api_id
        assert kb.external_api_name == "conn-extkb"
        # 前后空白被 strip
        assert kb.external_knowledge_id == "ds-42"
        # embedding 配置强制清空
        assert kb.embedding_model is None
        assert kb.embedding_dim is None

        # 列表返回 provider
        items = await kb_service.list_kbs(db, user)
        assert any(i.id == kb.id and i.provider == "external" for i in items)


async def test_create_external_kb_requires_api_and_knowledge_id(require_test_db):
    async with TestSessionLocal() as db:
        user = await _seed_user(db, "extreq")
        api_id = await _seed_api(db, user, "extreq")

        with pytest.raises(BadRequestError):
            await kb_service.create_kb(
                db, user,
                KnowledgeBaseCreate(name="A", provider="external"),
            )
        with pytest.raises(BadRequestError):
            await kb_service.create_kb(
                db, user,
                KnowledgeBaseCreate(
                    name="B", provider="external",
                    external_api_id=api_id, external_knowledge_id="   ",
                ),
            )


async def test_update_external_kb_rejects_local_fields(require_test_db, monkeypatch):
    async with TestSessionLocal() as db:
        user = await _seed_user(db, "extupd")
        api_id = await _seed_api(db, user, "extupd")
        kb = await kb_service.create_kb(
            db, user,
            KnowledgeBaseCreate(
                name="ExtKB", provider="external",
                external_api_id=api_id, external_knowledge_id="ds-1",
            ),
        )

        for payload in (
            KnowledgeBaseUpdate(embedding_model="bge-m3"),
            KnowledgeBaseUpdate(parse_type="qa"),
            KnowledgeBaseUpdate(chunk_size=800),
        ):
            with pytest.raises(BadRequestError):
                await kb_service.update_kb(db, kb.id, user, payload)

        # 正常字段可改，且不触发重嵌
        called = False

        async def fake_reembed(*a, **kw):
            nonlocal called
            called = True

        monkeypatch.setattr(document_service, "reembed_kb_documents", fake_reembed)
        info = await kb_service.update_kb(
            db, kb.id, user,
            KnowledgeBaseUpdate(
                name="Renamed",
                retrieval=RetrievalConfig(top_k=7, score_threshold_enabled=True,
                                          score_threshold=0.3),
            ),
        )
        assert info.name == "Renamed"
        assert info.retrieval.top_k == 7
        assert called is False


# ── external_retrieval.retrieve（纯 HTTP，无 DB）────────

async def test_retrieve_maps_request_and_records(install_transport):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "records": [
                {"content": "hello world", "score": 0.91, "title": "Doc A",
                 "metadata": {"path": "/a.md"}},
                {"content": "second", "score": 0.5, "title": "Doc B", "metadata": {}},
            ]
        })

    install_transport(handler)
    api = _make_api_entity("https://rag.example.com/base/")
    records = await external_retrieval.retrieve(
        api, "ds-1", "hello", top_k=5, score_threshold=0.2,
    )
    assert captured["url"] == "https://rag.example.com/base/retrieval"
    assert captured["auth"] == "Bearer sk-plain-key"
    assert captured["body"] == {
        "knowledge_id": "ds-1",
        "query": "hello",
        "retrieval_setting": {"top_k": 5, "score_threshold": 0.2},
    }
    assert len(records) == 2
    assert records[0]["content"] == "hello world"


async def test_retrieve_empty_records(install_transport):
    install_transport(lambda req: httpx.Response(200, json={"records": []}))
    api = _make_api_entity()
    records = await external_retrieval.retrieve(
        api, "ds-1", "q", top_k=3, score_threshold=0.0,
    )
    assert records == []


async def test_retrieve_auth_error_1002(install_transport):
    install_transport(lambda req: httpx.Response(
        403, json={"error_code": 1002, "error_msg": "Authorization failed"},
    ))
    api = _make_api_entity()
    with pytest.raises(external_retrieval.ExternalRetrievalError) as ei:
        await external_retrieval.retrieve(api, "ds-1", "q", top_k=3, score_threshold=0.0)
    assert ei.value.message_key == "errors.knowledge.external_auth_failed"


async def test_retrieve_upstream_kb_not_found_2001(install_transport):
    install_transport(lambda req: httpx.Response(
        404, json={"error_code": 2001, "error_msg": "knowledge does not exist"},
    ))
    api = _make_api_entity()
    with pytest.raises(external_retrieval.ExternalRetrievalError) as ei:
        await external_retrieval.retrieve(api, "ds-1", "q", top_k=3, score_threshold=0.0)
    assert ei.value.message_key == "errors.knowledge.external_kb_not_found_upstream"


async def test_retrieve_http_500_and_connect_error(install_transport):
    install_transport(lambda req: httpx.Response(500, text="boom"))
    api = _make_api_entity()
    with pytest.raises(external_retrieval.ExternalRetrievalError) as ei:
        await external_retrieval.retrieve(api, "ds-1", "q", top_k=3, score_threshold=0.0)
    assert ei.value.message_key == "errors.knowledge.external_retrieval_failed"

    def raise_connect(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    install_transport(raise_connect)
    with pytest.raises(external_retrieval.ExternalRetrievalError):
        await external_retrieval.retrieve(api, "ds-1", "q", top_k=3, score_threshold=0.0)


async def test_retrieve_non_json_and_missing_records(install_transport):
    install_transport(lambda req: httpx.Response(200, text="<html>oops</html>"))
    api = _make_api_entity()
    with pytest.raises(external_retrieval.ExternalRetrievalError):
        await external_retrieval.retrieve(api, "ds-1", "q", top_k=3, score_threshold=0.0)

    install_transport(lambda req: httpx.Response(200, json={"data": []}))
    with pytest.raises(external_retrieval.ExternalRetrievalError):
        await external_retrieval.retrieve(api, "ds-1", "q", top_k=3, score_threshold=0.0)


def test_record_to_hit_clamps_and_synthesizes():
    hit = external_retrieval._record_to_hit(
        {"content": "c", "score": 1.7, "title": "T", "metadata": {"k": "v"}}, 3,
    )
    assert hit.score == 1.0
    assert hit.chunk_id == "ext-3"
    assert hit.chunk_ordinal == 3
    assert hit.document_id == ""
    assert hit.document_title == "T"
    assert hit.snippet == "c"
    assert hit.metadata == {"k": "v"}
    # metadata 非 dict → None；score 非法 → 0
    hit2 = external_retrieval._record_to_hit(
        {"content": "c", "score": "bad", "metadata": [1]}, 0,
    )
    assert hit2.score == 0.0
    assert hit2.metadata is None


# ── external_retrieval.search（DB required）─────────────

async def test_search_external_end_to_end(require_test_db, install_transport):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "records": [
                {"content": f"rec {i}", "score": 0.9 - i * 0.1,
                 "title": f"Doc {i}", "metadata": {}}
                for i in range(5)
            ]
        })

    install_transport(handler)
    async with TestSessionLocal() as db:
        user = await _seed_user(db, "e2e")
        api_id = await _seed_api(db, user, "e2e")
        kb_info = await kb_service.create_kb(
            db, user,
            KnowledgeBaseCreate(
                name="ExtKB", provider="external",
                external_api_id=api_id, external_knowledge_id="ds-1",
            ),
        )
        kb = (
            await db.execute(
                select(KnowledgeBase).where(KnowledgeBase.id == kb_info.id)
            )
        ).scalar_one()

        result = await external_retrieval.search(
            db, kb, "hello", top_k=3, score_threshold=0.1,
        )
        assert result.mode == "external"
        # 上游超发 5 条，top_k=3 截断
        assert len(result.hits) == 3
        assert result.hits[0].document_title == "Doc 0"
        assert result.similarity_threshold == 0.1

        # 空 query 直接返回空结果，不触发 HTTP
        empty = await external_retrieval.search(
            db, kb, "   ", top_k=3, score_threshold=0.0,
        )
        assert empty.hits == [] and empty.mode == "external"


async def test_search_external_api_deleted_raises(require_test_db, install_transport):
    install_transport(lambda req: httpx.Response(200, json={"records": []}))
    async with TestSessionLocal() as db:
        user = await _seed_user(db, "apidel")
        api_id = await _seed_api(db, user, "apidel")
        kb_info = await kb_service.create_kb(
            db, user,
            KnowledgeBaseCreate(
                name="ExtKB", provider="external",
                external_api_id=api_id, external_knowledge_id="ds-1",
            ),
        )
        # 直接软删连接（绕过引用守卫），检索应报连接不存在
        row = (
            await db.execute(
                select(ExternalKnowledgeApi).where(ExternalKnowledgeApi.id == api_id)
            )
        ).scalar_one()
        row.soft_delete()
        await db.commit()

        kb = (
            await db.execute(
                select(KnowledgeBase).where(KnowledgeBase.id == kb_info.id)
            )
        ).scalar_one()
        with pytest.raises(NotFoundError):
            await external_retrieval.search(db, kb, "q", top_k=3, score_threshold=0.0)


# ── API 层分流与文档守卫（DB required，直调 handler）────

async def test_search_endpoint_routes_to_external(require_test_db, monkeypatch):
    from app.api.knowledge_bases import search_knowledge_base

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "route")
        api_id = await _seed_api(db, user, "route")
        kb = await kb_service.create_kb(
            db, user,
            KnowledgeBaseCreate(
                name="ExtKB", provider="external",
                external_api_id=api_id, external_knowledge_id="ds-1",
                retrieval=RetrievalConfig(
                    top_k=4, score_threshold_enabled=True, score_threshold=0.25,
                ),
            ),
        )

        captured: dict = {}

        async def fake_retrieve(api, knowledge_id, query, *, top_k, score_threshold):
            captured.update(
                knowledge_id=knowledge_id, query=query,
                top_k=top_k, score_threshold=score_threshold,
            )
            return [{"content": "x", "score": 0.8, "title": "T", "metadata": {}}]

        local_called = False

        async def fake_local_search(*a, **kw):
            nonlocal local_called
            local_called = True

        monkeypatch.setattr(external_retrieval, "retrieve", fake_retrieve)
        monkeypatch.setattr(document_service, "search", fake_local_search)

        resp = await search_knowledge_base(
            kb_id=kb.id, q="hello", x_project_id=None,
            limit=None, similarity_threshold=None, vector_weight=None,
            rerank_model=None, search_method=None,
            user=user, db=db,
        )
        assert resp["code"] == 0
        data = resp["data"]
        assert data["mode"] == "external"
        assert len(data["hits"]) == 1
        assert data["hits"][0]["document_title"] == "T"
        # 未显式传参时回退 KB 保存的检索设置
        assert captured["top_k"] == 4
        assert captured["score_threshold"] == 0.25
        assert captured["knowledge_id"] == "ds-1"
        assert local_called is False


async def test_upload_and_preview_rejected_for_external_kb(require_test_db):
    import io

    from fastapi import HTTPException, UploadFile

    from app.api.knowledge_bases import preview_upload_chunks, upload_document

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "guard")
        api_id = await _seed_api(db, user, "guard")
        kb = await kb_service.create_kb(
            db, user,
            KnowledgeBaseCreate(
                name="ExtKB", provider="external",
                external_api_id=api_id, external_knowledge_id="ds-1",
            ),
        )

        upload = UploadFile(filename="a.md", file=io.BytesIO(b"# hi"))
        with pytest.raises(HTTPException) as ei:
            await upload_document(
                kb_id=kb.id, file=upload,
                parse_type=None, chunk_size=None, chunk_overlap=None,
                user=user, db=db,
            )
        assert ei.value.status_code == 400
        assert ei.value.detail["message_key"] == "errors.knowledge.external_kb_no_documents"

        upload2 = UploadFile(filename="a.md", file=io.BytesIO(b"# hi"))
        with pytest.raises(HTTPException) as ei2:
            await preview_upload_chunks(
                kb_id=kb.id, file=upload2,
                parse_type="general", chunk_size=500, chunk_overlap=0,
                user=user, db=db,
            )
        assert ei2.value.status_code == 400


async def test_local_kb_search_regression(require_test_db, monkeypatch):
    """本地 KB 检索路径不受分流影响（防回归）。"""
    from app.api.knowledge_bases import search_knowledge_base
    from app.schemas.knowledge import KnowledgeSearchResult

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "localreg")
        kb = await kb_service.create_kb(
            db, user, KnowledgeBaseCreate(name="LocalKB"),
        )

        async def fake_local_search(*a, **kw):
            return KnowledgeSearchResult(query="q", hits=[], mode="ilike")

        external_called = False

        async def fake_external_search(*a, **kw):
            nonlocal external_called
            external_called = True

        monkeypatch.setattr(document_service, "search", fake_local_search)
        monkeypatch.setattr(external_retrieval, "search", fake_external_search)

        resp = await search_knowledge_base(
            kb_id=kb.id, q="q", x_project_id=None,
            limit=None, similarity_threshold=None, vector_weight=None,
            rerank_model=None, search_method=None,
            user=user, db=db,
        )
        assert resp["data"]["mode"] == "ilike"
        assert external_called is False


# ── Dify 适配器测试（纯 HTTP，无 DB）────────────────────

def _make_dify_api_entity(endpoint: str = "https://dify.example.com/v1") -> ExternalKnowledgeApi:
    return ExternalKnowledgeApi(
        id="api-dify",
        name="dify-conn",
        endpoint=endpoint,
        api_key_encrypted=encrypt_sensitive("sk-dify-key"),
        adapter_type="dify",
        created_by="user-x",
    )


async def test_dify_retrieve_maps_request_and_records(monkeypatch):
    from app.services.knowledge import dify_adapter

    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "records": [
                {
                    "segment": {
                        "id": "seg-1",
                        "position": 1,
                        "content": "Dify doc content",
                        "document": {"id": "doc-1", "name": "dify-doc.txt"},
                        "word_count": 42,
                    },
                    "score": 0.92,
                    "tsne_position": None,
                },
            ],
        })

    def _make_client(timeout: float = 0.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(dify_adapter, "_make_client", _make_client)

    api = _make_dify_api_entity()
    records = await dify_adapter.retrieve(
        api, "dataset-uuid", "hello", top_k=5, score_threshold=0.3,
    )
    assert captured["url"] == "https://dify.example.com/v1/datasets/dataset-uuid/retrieve"
    assert captured["auth"] == "Bearer sk-dify-key"
    body = captured["body"]
    assert body["query"] == "hello"
    assert body["retrieval_model"]["top_k"] == 5
    assert body["retrieval_model"]["score_threshold"] == 0.3
    assert body["retrieval_model"]["score_threshold_enabled"] is True

    assert len(records) == 1
    rec = records[0]
    assert rec["content"] == "Dify doc content"
    assert rec["score"] == 0.92
    assert rec["title"] == "dify-doc.txt"
    assert rec["metadata"]["segment_id"] == "seg-1"
    assert rec["metadata"]["document_id"] == "doc-1"


async def test_dify_retrieve_normalizes_base_url(monkeypatch):
    from app.services.knowledge import dify_adapter

    captured_url = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_url["url"] = str(request.url)
        return httpx.Response(200, json={"records": []})

    def _make_client(timeout: float = 0.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(dify_adapter, "_make_client", _make_client)

    # endpoint 不含 /v1 -> 自动补全
    api = _make_dify_api_entity("https://dify.example.com/")
    await dify_adapter.retrieve(api, "ds-1", "q", top_k=3, score_threshold=0.0)
    assert captured_url["url"] == "https://dify.example.com/v1/datasets/ds-1/retrieve"


async def test_dify_list_datasets(monkeypatch):
    from app.services.knowledge import dify_adapter

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "data": [
                {
                    "id": "ds-aaa",
                    "name": "Product Docs",
                    "description": "Technical documentation",
                    "document_count": 15,
                    "word_count": 50000,
                    "indexing_technique": "high_quality",
                    "embedding_model": "text-embedding-3-small",
                    "created_at": 1741267200,
                },
                {
                    "id": "ds-bbb",
                    "name": "FAQ",
                    "description": "",
                    "document_count": 3,
                    "word_count": 1200,
                    "indexing_technique": "economy",
                    "embedding_model": None,
                    "created_at": 1741000000,
                },
            ],
            "has_more": False,
            "limit": 100,
            "total": 2,
            "page": 1,
        })

    def _make_client(timeout: float = 0.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(dify_adapter, "_make_client", _make_client)

    api = _make_dify_api_entity()
    datasets = await dify_adapter.list_datasets(api)
    assert len(datasets) == 2
    assert datasets[0].id == "ds-aaa"
    assert datasets[0].name == "Product Docs"
    assert datasets[0].document_count == 15
    assert datasets[1].id == "ds-bbb"
    assert datasets[1].document_count == 3


async def test_dify_retrieve_auth_error(monkeypatch):
    from app.services.knowledge import dify_adapter

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "Invalid API key"})

    def _make_client(timeout: float = 0.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(dify_adapter, "_make_client", _make_client)

    api = _make_dify_api_entity()
    with pytest.raises(dify_adapter.DifyAdapterError) as ei:
        await dify_adapter.retrieve(api, "ds-1", "q", top_k=3, score_threshold=0.0)
    assert ei.value.message_key == "errors.knowledge.external_auth_failed"


async def test_dify_retrieve_not_found(monkeypatch):
    from app.services.knowledge import dify_adapter

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Dataset not found"})

    def _make_client(timeout: float = 0.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(dify_adapter, "_make_client", _make_client)

    api = _make_dify_api_entity()
    with pytest.raises(dify_adapter.DifyAdapterError) as ei:
        await dify_adapter.retrieve(api, "ds-1", "q", top_k=3, score_threshold=0.0)
    assert ei.value.message_key == "errors.knowledge.external_kb_not_found_upstream"


async def test_dify_retrieve_missing_records(monkeypatch):
    from app.services.knowledge import dify_adapter

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    def _make_client(timeout: float = 0.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(dify_adapter, "_make_client", _make_client)

    api = _make_dify_api_entity()
    with pytest.raises(dify_adapter.DifyAdapterError):
        await dify_adapter.retrieve(api, "ds-1", "q", top_k=3, score_threshold=0.0)


async def test_search_dify_adapter_end_to_end(require_test_db, monkeypatch):
    """Dify 类型连接的 search 端到端测试：检索分流到 dify_adapter。"""
    from app.services.knowledge import dify_adapter

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "records": [
                {
                    "segment": {
                        "id": f"seg-{i}",
                        "position": i + 1,
                        "content": f"record {i}",
                        "document": {"id": f"doc-{i}", "name": f"Doc {i}"},
                    },
                    "score": 0.9 - i * 0.1,
                }
                for i in range(3)
            ],
        })

    def _make_client(timeout: float = 0.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(dify_adapter, "_make_client", _make_client)

    async with TestSessionLocal() as db:
        user = await _seed_user(db, "difye2e")
        # 创建 Dify 类型的 API 连接
        info = await external_api_service.create_api(
            db, user,
            ExternalKnowledgeApiCreate(
                name="dify-conn",
                endpoint="https://dify.example.com/v1",
                api_key="sk-dify-test",
                adapter_type="dify",
            ),
        )
        assert info.adapter_type == "dify"

        kb_info = await kb_service.create_kb(
            db, user,
            KnowledgeBaseCreate(
                name="DifyKB", provider="external",
                external_api_id=info.id, external_knowledge_id="ds-test",
            ),
        )
        kb = (
            await db.execute(
                select(KnowledgeBase).where(KnowledgeBase.id == kb_info.id)
            )
        ).scalar_one()

        result = await external_retrieval.search(
            db, kb, "hello", top_k=3, score_threshold=0.1,
        )
        assert result.mode == "external"
        assert len(result.hits) == 3
        assert result.hits[0].document_title == "Doc 0"
        assert result.hits[0].snippet == "record 0"
        assert result.hits[0].score == 0.9
