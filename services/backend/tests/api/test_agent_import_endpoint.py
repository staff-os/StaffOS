import io
from contextlib import asynccontextmanager

import pytest

from app.models.instance import InstanceStatus
from app.services import agent_bundle_service as svc


def _bundle_bytes():
    return svc.build_export_bundle(
        agent={"display_name": "小安", "label": "安全分析师", "description": "d",
               "style": None, "theme_color": None, "avatar_url": None},
        skills=[{"skill": {"slug": "alpha-skill", "name": "alpha", "version": "1.0.0",
                         "source": "official", "category": "tools"}}],
        skill_entries={"alpha/SKILL.md": b"# Alpha"},
        memory_entries={"AGENTS.md": b"persona"},
        disabled=[],
        source={"edition": "ce", "instance_id": "i1", "runtime": "openclaw"},
    )


@pytest.mark.asyncio
async def test_parse_endpoint_returns_summary(portal_client):
    files = {"file": ("agent.dca", io.BytesIO(_bundle_bytes()), "application/zip")}
    resp = await portal_client.post("/api/v1/agent-bundles/parse", files=files)
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["agent"]["display_name"] == "小安"
    assert any(s["skill_name"] == "alpha" for s in data["skills"])
    assert any(m["path"] == "AGENTS.md" for m in data["memory"])


@pytest.mark.asyncio
async def test_parse_endpoint_rejects_bad_zip(portal_client):
    files = {"file": ("x.dca", io.BytesIO(b"not a zip"), "application/zip")}
    resp = await portal_client.post("/api/v1/agent-bundles/parse", files=files)
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_import_requires_running(portal_client, test_instance_fixture):
    files = {"file": ("agent.dca", io.BytesIO(_bundle_bytes()), "application/zip")}
    resp = await portal_client.post(
        f"/api/v1/instances/{test_instance_fixture.id}/import-bundle", files=files,
    )
    assert resp.status_code == 503
    assert resp.json()["message_key"] == "errors.enterprise_files.instance_not_running"


@pytest.mark.asyncio
async def test_import_happy_path(portal_client, db_session, test_instance_fixture, monkeypatch):
    test_instance_fixture.status = InstanceStatus.running
    db_session.add(test_instance_fixture)
    await db_session.commit()

    writes: dict[str, bytes] = {}

    class FakeFS:
        async def write_binary(self, path, data):
            writes[path] = data

        async def read_text(self, path):
            return None

    @asynccontextmanager
    async def fake_remote_fs(instance, db):
        yield FakeFS()
    monkeypatch.setattr(svc, "remote_fs", fake_remote_fs)

    from app.services import skill_service

    async def fake_get_skill_by_slug(db, slug):
        return None

    async def fake_create_skill(db, req, user_id=None):
        return {"slug": req.slug}

    async def fake_install_skill(db, instance_id, skill_slug):
        return {}
    monkeypatch.setattr(skill_service, "get_skill_by_slug", fake_get_skill_by_slug)
    monkeypatch.setattr(skill_service, "create_skill", fake_create_skill)
    monkeypatch.setattr(skill_service, "install_skill", fake_install_skill)

    files = {"file": ("agent.dca", io.BytesIO(_bundle_bytes()), "application/zip")}
    resp = await portal_client.post(
        f"/api/v1/instances/{test_instance_fixture.id}/import-bundle", files=files,
    )
    assert resp.status_code == 200
    report = resp.json()["data"]
    assert report["persona_applied"] is True
    assert report["memory_written"] == 1
    assert report["skills"]["installed"] == ["alpha-skill"]
    assert writes[".openclaw/AGENTS.md"] == b"persona"
