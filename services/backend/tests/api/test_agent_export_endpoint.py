import io
import zipfile
from contextlib import asynccontextmanager

import pytest

from app.models.instance import InstanceStatus


@pytest.mark.asyncio
async def test_export_requires_running(portal_client, test_instance_fixture):
    # fixture default status == "creating"
    resp = await portal_client.get(f"/api/v1/instances/{test_instance_fixture.id}/export")
    assert resp.status_code == 503
    body = resp.json()
    assert body["message_key"] == "errors.enterprise_files.instance_not_running"


@pytest.mark.asyncio
async def test_export_happy_path(portal_client, db_session, test_instance_fixture, monkeypatch):
    test_instance_fixture.status = InstanceStatus.running
    db_session.add(test_instance_fixture)
    await db_session.commit()

    class FakeFS:
        async def list_dir(self, path):
            p = path.rstrip("/")
            if p.endswith("/skills"):
                return [{"name": "alpha", "is_dir": True, "size": 0, "modified_at": 0.0}]
            if p.endswith("/skills/alpha"):
                return [{"name": "SKILL.md", "is_dir": False, "size": 7, "modified_at": 0.0}]
            if p == ".openclaw":
                return [{"name": "AGENTS.md", "is_dir": False, "size": 7, "modified_at": 0.0}]
            return None

        async def read_binary(self, path):
            if path.endswith("SKILL.md"):
                return b"# Alpha"
            if path.endswith("AGENTS.md"):
                return b"persona"
            return None

        async def read_text(self, path):
            if path.endswith("openclaw.json"):
                return "{}"
            return None

    @asynccontextmanager
    async def fake_remote_fs(instance, db):
        yield FakeFS()

    from app.services import agent_bundle_service
    monkeypatch.setattr(agent_bundle_service, "remote_fs", fake_remote_fs)

    async def fake_get_instance_skill_records(db, instance_id):
        return []

    from app.services import skill_service
    monkeypatch.setattr(skill_service, "get_instance_skill_records", fake_get_instance_skill_records)

    resp = await portal_client.get(f"/api/v1/instances/{test_instance_fixture.id}/export")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    assert "attachment" in resp.headers["content-disposition"]
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    assert "manifest.json" in zf.namelist()
    assert "skills/alpha/SKILL.md" in zf.namelist()
    assert "memory/AGENTS.md" in zf.namelist()
