"""Tests for workbench run control & replay endpoints."""

import pytest


@pytest.mark.asyncio
async def test_get_run_returns_metadata(portal_client, db_session, agent_run_fixture):
    resp = await portal_client.get(f"/api/v1/workbench/runs/{agent_run_fixture.id}")
    assert resp.status_code == 200
    body = resp.json()["data"]
    assert body["id"] == agent_run_fixture.id
    assert body["status"] == agent_run_fixture.status


@pytest.mark.asyncio
async def test_events_since(portal_client, agent_run_with_events_fixture):
    run, total = agent_run_with_events_fixture  # 5 events
    resp = await portal_client.get(
        f"/api/v1/workbench/runs/{run.id}/events?since=2"
    )
    body = resp.json()["data"]
    assert len(body["events"]) == 3
    assert body["events"][0]["event_id"] == 3


@pytest.mark.asyncio
async def test_abort_run(portal_client, db_session, agent_run_fixture):
    resp = await portal_client.post(
        f"/api/v1/workbench/runs/{agent_run_fixture.id}/abort"
    )
    assert resp.status_code == 200
    await db_session.refresh(agent_run_fixture)
    assert agent_run_fixture.status == "aborted"
