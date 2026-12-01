"""Tests for ClawHubAdapter (SkillHub ClawHub-compatible /api/v1 integration)."""

from __future__ import annotations

import io
import tarfile

import httpx
import pytest

from app.services.clawhub_adapter import (
    ClawHubAdapter,
    _ms_to_dt,
    _normalize_tags,
)


def _make_adapter(handler) -> ClawHubAdapter:
    """Build an adapter whose http client is backed by a MockTransport handler."""
    adapter = ClawHubAdapter(
        registry_id="clawhub",
        registry_name="SkillHub",
        base_url="https://skillhub.example.com",
        api_key="tok",
    )
    adapter._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return adapter


# ═══════════════════════════════════════════════════
#  helper unit tests
# ═══════════════════════════════════════════════════


class TestHelpers:
    def test_ms_to_dt_valid(self):
        dt = _ms_to_dt(1776396931387)
        assert dt is not None
        assert dt.year == 2026

    def test_ms_to_dt_none(self):
        assert _ms_to_dt(None) is None
        assert _ms_to_dt("bad") is None

    def test_normalize_tags_list(self):
        assert _normalize_tags(["a", "b"]) == ["a", "b"]

    def test_normalize_tags_dict_items(self):
        assert _normalize_tags({"items": ["x", "y"]}) == ["x", "y"]

    def test_normalize_tags_dict_keys(self):
        assert _normalize_tags({"ai": 1, "ops": 2}) == ["ai", "ops"]

    def test_normalize_tags_other(self):
        assert _normalize_tags(None) == []


# ═══════════════════════════════════════════════════
#  search routing + mapping
# ═══════════════════════════════════════════════════


class TestSearchSkills:
    @pytest.mark.asyncio
    async def test_keyword_hits_search_endpoint_with_0_based_page(self):
        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["path"] = request.url.path
            captured["page"] = request.url.params.get("page")
            captured["q"] = request.url.params.get("q")
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "slug": "git-helper",
                            "displayName": "Git Helper",
                            "summary": "helps with git",
                            "version": "1.2.0",
                            "score": 0.9,
                            "updatedAt": 1776396931387,
                        }
                    ]
                },
            )

        adapter = _make_adapter(handler)
        result = await adapter.search_skills(keyword="git", page=1, page_size=20)
        await adapter.close()

        assert captured["path"] == "/api/v1/search"
        assert captured["page"] == "0"  # 1-based → 0-based
        assert captured["q"] == "git"
        assert result is not None
        assert result.total == 1
        item = result.items[0]
        assert item.slug == "git-helper"
        assert item.name == "Git Helper"
        assert item.short_description == "helps with git"
        assert item.version == "1.2.0"
        assert item.source_registry == "clawhub"
        assert item.source_registry_name == "SkillHub"
        assert item.updated_at is not None

    @pytest.mark.asyncio
    async def test_empty_keyword_hits_skills_list(self):
        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["path"] = request.url.path
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "slug": "pdf-tools",
                            "displayName": "PDF Tools",
                            "summary": "pdf stuff",
                            "tags": ["doc", "pdf"],
                            "stats": {"installs": 42, "rating": 4.5},
                            "createdAt": 1776396931387,
                            "updatedAt": 1776396931387,
                            "latestVersion": {"version": "2.0.0"},
                        }
                    ],
                    "nextCursor": None,
                },
            )

        adapter = _make_adapter(handler)
        result = await adapter.search_skills(page=1, page_size=20)
        await adapter.close()

        assert captured["path"] == "/api/v1/skills"
        assert result is not None
        item = result.items[0]
        assert item.slug == "pdf-tools"
        assert item.name == "PDF Tools"
        assert item.version == "2.0.0"
        assert item.tags == ["doc", "pdf"]
        assert item.install_count == 42
        assert item.avg_rating == 4.5
        assert item.created_at is not None

    @pytest.mark.asyncio
    async def test_http_error_returns_none(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={"error": "boom"})

        adapter = _make_adapter(handler)
        result = await adapter.search_skills(keyword="x")
        await adapter.close()
        assert result is None


# ═══════════════════════════════════════════════════
#  get_skill mapping
# ═══════════════════════════════════════════════════


class TestGetSkill:
    @pytest.mark.asyncio
    async def test_detail_mapping(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/api/v1/skills/my-skill"
            return httpx.Response(
                200,
                json={
                    "skill": {
                        "slug": "my-skill",
                        "displayName": "My Skill",
                        "summary": "does things",
                        "tags": ["a"],
                        "stats": {"installs": 7},
                        "createdAt": 1776396931387,
                        "updatedAt": 1776396931387,
                    },
                    "latestVersion": {"version": "3.1.4"},
                    "moderation": {"verdict": "approved"},
                },
            )

        adapter = _make_adapter(handler)
        detail = await adapter.get_skill("my-skill")
        await adapter.close()

        assert detail is not None
        assert detail.slug == "my-skill"
        assert detail.name == "My Skill"
        assert detail.version == "3.1.4"
        assert detail.install_count == 7
        assert detail.review_status == "approved"


# ═══════════════════════════════════════════════════
#  get_manifest: resolve + download tar → manifest dict
# ═══════════════════════════════════════════════════


def _build_tar(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, content in files.items():
            data = content.encode("utf-8")
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class TestGetManifest:
    @pytest.mark.asyncio
    async def test_resolve_then_download_assembles_manifest(self):
        tar_bytes = _build_tar(
            {
                "my-skill/SKILL.md": "---\nname: my-skill\ndescription: d\n---\nbody",
                "my-skill/ref.md": "reference",
            }
        )

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v1/resolve":
                return httpx.Response(200, json={"match": {"version": "1.0.0"}})
            if request.url.path == "/api/v1/download":
                assert request.url.params.get("version") == "1.0.0"
                return httpx.Response(
                    200,
                    content=tar_bytes,
                    headers={"Content-Type": "application/gzip"},
                )
            return httpx.Response(404)

        adapter = _make_adapter(handler)
        manifest = await adapter.get_manifest("my-skill")
        await adapter.close()

        assert manifest is not None
        assert manifest["skill"]["name"] == "my-skill"
        paths = {f["path"] for f in manifest["skill"]["files"]}
        # 顶层目录前缀被剥离
        assert paths == {"SKILL.md", "ref.md"}
        skill_md = next(f for f in manifest["skill"]["files"] if f["path"] == "SKILL.md")
        assert "name: my-skill" in skill_md["content"]

    @pytest.mark.asyncio
    async def test_empty_tar_returns_none(self):
        empty_tar = _build_tar({})

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v1/resolve":
                return httpx.Response(200, json={"match": {"version": "1.0.0"}})
            return httpx.Response(200, content=empty_tar)

        adapter = _make_adapter(handler)
        manifest = await adapter.get_manifest("my-skill")
        await adapter.close()
        assert manifest is None


# ═══════════════════════════════════════════════════
#  no-op endpoints
# ═══════════════════════════════════════════════════


class TestNoop:
    @pytest.mark.asyncio
    async def test_unsupported_endpoints(self):
        adapter = ClawHubAdapter()
        try:
            assert await adapter.get_tags() is None
            assert await adapter.get_synergies("s") is None
            assert await adapter.publish_skill({}) is None
            assert await adapter.report_install("s") is False
            assert await adapter.report_effectiveness("s", "m", 1.0) is False
        finally:
            await adapter.close()
