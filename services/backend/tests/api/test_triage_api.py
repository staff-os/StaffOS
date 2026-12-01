"""分诊 API：SSE 事件契约、幂等复用、confirm 权限与落地。"""

import json

import pytest

from app.api.portal import triage as triage_api
from app.models.triage_decision import TriageDecision, TriageStatus
from app.schemas.triage import TriagePlan
from app.services.triage.matcher import Candidate

TRIAGE_URL = "/api/v1/workbench/triage"


def _candidate(instance_id: str, name: str, cluster: str = "c1") -> Candidate:
    return Candidate(
        instance_id=instance_id, name=name, description="", summary="",
        keywords=[], cluster_id=cluster, online=True, score=0.9,
    )


def _parse_sse(body: str) -> list[dict]:
    """解析 SSE 流，返回 payload 列表。"""
    events = []
    for block in body.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        lines = block.split("\n")
        assert lines[0] == "event: triage", lines[0]
        events.append(json.loads(lines[1].removeprefix("data: ")))
    return events


@pytest.fixture
def stub_pipeline(monkeypatch):
    """把召回/决策/落地全部替换为可控桩，只测 API 层契约。"""
    state = {
        "candidates": [_candidate("i1", "数据分析师"), _candidate("i2", "文案助手")],
        "plan": None,
        "session_id": "sess-1",
        "workspace_id": "ws-wb",
    }

    async def _recall(db, user_id, objective, limit=8):
        return state["candidates"]

    async def _decide(db, objective, candidates):
        return state["plan"]

    async def _bind_single(db, workspace_id, user_id, instance_id, title=""):
        return state["session_id"]

    async def _workbench_ws(db, user):
        return state["workspace_id"]

    monkeypatch.setattr(triage_api.matcher, "recall_candidates", _recall)
    monkeypatch.setattr(triage_api.planner, "decide", _decide)
    monkeypatch.setattr(triage_api.executor, "bind_single", _bind_single)
    monkeypatch.setattr(triage_api, "_workbench_workspace_id", _workbench_ws)
    return state


# ── 纯辅助函数 ──────────────────────────────────────

def test_objective_hash_ignores_surrounding_whitespace():
    assert triage_api.objective_hash(" 查备案 ") == triage_api.objective_hash("查备案")
    assert triage_api.objective_hash("a") != triage_api.objective_hash("b")


def test_sse_uses_dedicated_event_name_and_keeps_unicode():
    raw = triage_api._sse({"type": "started", "objective": "查备案"})
    assert raw.startswith("event: triage\ndata: ")
    assert "查备案" in raw
    assert raw.endswith("\n\n")


# ── SSE 契约 ────────────────────────────────────────

async def test_high_confidence_single_streams_through_to_ready(
    portal_client, stub_pipeline, db_session,
):
    stub_pipeline["plan"] = TriagePlan(
        decision="single", chosen_ids=["i1"], confidence=0.9,
        reason="会做报表", llm_used=True, needs_confirm=False,
    )

    resp = await portal_client.post(TRIAGE_URL, json={"objective": "做个季度报表"})
    assert resp.status_code == 200

    events = _parse_sse(resp.text)
    assert [e["type"] for e in events] == [
        "started", "candidates", "decided", "ready",
    ]
    assert [c["instance_id"] for c in events[1]["candidates"]] == ["i1", "i2"]

    ready = events[-1]["decision"]
    assert ready["decision"] == "single"
    assert ready["status"] == TriageStatus.done
    assert ready["result_session_id"] == "sess-1"
    assert ready["result_workspace_id"] == "ws-wb"


async def test_group_plan_stops_at_confirm_required(portal_client, stub_pipeline):
    stub_pipeline["plan"] = TriagePlan(
        decision="group", chosen_ids=["i1", "i2"], coordinator_id="i2",
        confidence=0.85, reason="报表加邮件", group_name="季度汇报",
        llm_used=True, needs_confirm=True,
    )

    resp = await portal_client.post(
        TRIAGE_URL, json={"objective": "做报表并起草对外邮件"},
    )
    events = _parse_sse(resp.text)

    assert [e["type"] for e in events] == [
        "started", "candidates", "decided", "confirm_required",
    ]
    decision = events[-1]["decision"]
    assert decision["status"] == TriageStatus.pending
    assert decision["chosen_ids"] == ["i1", "i2"]
    assert decision["coordinator_id"] == "i2"
    assert decision["group_name"] == "季度汇报"
    assert decision["result_workspace_id"] is None


async def test_low_confidence_single_waits_for_confirm(portal_client, stub_pipeline):
    stub_pipeline["plan"] = TriagePlan(
        decision="single", chosen_ids=["i1"], confidence=0.5,
        llm_used=True, needs_confirm=True,
    )

    resp = await portal_client.post(TRIAGE_URL, json={"objective": "做个报表"})
    events = _parse_sse(resp.text)

    assert events[-1]["type"] == "confirm_required"
    assert events[-1]["decision"]["result_session_id"] is None


async def test_pipeline_failure_emits_failed_instead_of_breaking_stream(
    portal_client, stub_pipeline, monkeypatch,
):
    async def _boom(*args, **kwargs):
        raise RuntimeError("recall exploded")

    monkeypatch.setattr(triage_api.matcher, "recall_candidates", _boom)

    resp = await portal_client.post(TRIAGE_URL, json={"objective": "做个报表"})
    assert resp.status_code == 200

    events = _parse_sse(resp.text)
    assert [e["type"] for e in events] == ["started", "failed"]


async def test_empty_objective_is_rejected(portal_client):
    resp = await portal_client.post(TRIAGE_URL, json={"objective": "   "})
    assert resp.status_code >= 400


async def test_completed_group_is_reused_within_window(
    portal_client, stub_pipeline, db_session, test_user_fixture,
):
    objective = "做报表并起草对外邮件"
    existing = TriageDecision(
        user_id=test_user_fixture.id,
        objective=objective,
        objective_hash=triage_api.objective_hash(objective),
        decision="group",
        chosen_ids=["i1", "i2"],
        coordinator_id="i2",
        status=TriageStatus.done,
        result_workspace_id="ws-existing",
    )
    db_session.add(existing)
    await db_session.commit()

    resp = await portal_client.post(TRIAGE_URL, json={"objective": objective})
    events = _parse_sse(resp.text)

    assert [e["type"] for e in events] == ["started", "ready"]
    assert events[-1]["reused"] is True
    assert events[-1]["decision"]["result_workspace_id"] == "ws-existing"


# ── confirm ────────────────────────────────────────

@pytest.fixture
async def pending_group_decision(db_session, test_user_fixture):
    record = TriageDecision(
        user_id=test_user_fixture.id,
        objective="做报表并起草对外邮件",
        objective_hash=triage_api.objective_hash("做报表并起草对外邮件"),
        decision="group",
        candidate_ids=["i1", "i2"],
        chosen_ids=["i1", "i2"],
        coordinator_id="i2",
        confidence=0.85,
        status=TriageStatus.pending,
    )
    db_session.add(record)
    await db_session.commit()
    await db_session.refresh(record)
    return record


async def test_reject_marks_decision_rejected(portal_client, pending_group_decision):
    resp = await portal_client.post(
        f"{TRIAGE_URL}/{pending_group_decision.id}/confirm",
        json={"approved": False},
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["status"] == TriageStatus.rejected


async def test_confirm_group_forms_workspace(
    portal_client, pending_group_decision, monkeypatch,
):
    seen = {}

    async def _form_group(db, user_id, member_ids, **kwargs):
        seen.update({"member_ids": member_ids, **kwargs})
        return "ws-new", member_ids

    async def _allow(db, current_user, instance_ids):
        return None

    monkeypatch.setattr(triage_api.executor, "form_group", _form_group)
    monkeypatch.setattr(triage_api, "_ensure_all_conversable", _allow)

    resp = await portal_client.post(
        f"{TRIAGE_URL}/{pending_group_decision.id}/confirm",
        json={"approved": True},
    )
    assert resp.status_code == 200

    data = resp.json()["data"]
    assert data["status"] == TriageStatus.done
    assert data["result_workspace_id"] == "ws-new"
    assert data["coordinator_id"] == "i2"
    assert seen["member_ids"] == ["i1", "i2"]


async def test_confirm_with_single_override_binds_session(
    portal_client, pending_group_decision, monkeypatch,
):
    async def _bind_single(db, workspace_id, user_id, instance_id, title=""):
        return "sess-9"

    async def _workbench_ws(db, user):
        return "ws-wb"

    async def _allow(db, current_user, instance_ids):
        return None

    monkeypatch.setattr(triage_api.executor, "bind_single", _bind_single)
    monkeypatch.setattr(triage_api, "_workbench_workspace_id", _workbench_ws)
    monkeypatch.setattr(triage_api, "_ensure_all_conversable", _allow)

    resp = await portal_client.post(
        f"{TRIAGE_URL}/{pending_group_decision.id}/confirm",
        json={"approved": True, "agent_ids": ["i1"]},
    )
    data = resp.json()["data"]

    assert data["decision"] == "single"
    assert data["result_session_id"] == "sess-9"
    assert data["coordinator_id"] is None


async def test_confirm_twice_is_rejected(
    portal_client, pending_group_decision, monkeypatch,
):
    async def _form_group(db, user_id, member_ids, **kwargs):
        return "ws-new", member_ids

    async def _allow(db, current_user, instance_ids):
        return None

    monkeypatch.setattr(triage_api.executor, "form_group", _form_group)
    monkeypatch.setattr(triage_api, "_ensure_all_conversable", _allow)

    first = await portal_client.post(
        f"{TRIAGE_URL}/{pending_group_decision.id}/confirm", json={"approved": True},
    )
    assert first.status_code == 200

    second = await portal_client.post(
        f"{TRIAGE_URL}/{pending_group_decision.id}/confirm", json={"approved": True},
    )
    assert second.status_code >= 400


async def test_confirm_by_another_user_is_forbidden(
    client, pending_group_decision, db_session,
):
    """未覆盖 get_current_user 的 client 走真实鉴权，无凭证即被拒。"""
    resp = await client.post(
        f"{TRIAGE_URL}/{pending_group_decision.id}/confirm", json={"approved": True},
    )
    assert resp.status_code >= 400


async def test_confirm_unknown_decision_returns_404(portal_client):
    resp = await portal_client.post(
        f"{TRIAGE_URL}/does-not-exist/confirm", json={"approved": True},
    )
    assert resp.status_code == 404
