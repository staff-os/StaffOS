import pytest

from app.api import skills as skills_api
from app.core.config import get_staffos_webhook_base_url
from app.core.exceptions import BadRequestError
from app.schemas.skill import LearningCallbackPayload
from app.services.skill_service import (
    build_skill_callback_url,
    sign_skill_callback,
    verify_skill_callback_signature,
)


def test_sign_and_verify_skill_callback_signature():
    payload = LearningCallbackPayload(
        task_id="task-1",
        instance_id="inst-1",
        mode="learn",
        decision="learned",
    )

    sig = sign_skill_callback(payload.task_id, payload.instance_id, "learn")

    assert verify_skill_callback_signature(payload, "learn", sig) is True
    assert verify_skill_callback_signature(payload, "forget", sig) is False


def test_build_skill_callback_url_includes_signature_and_instance():
    url = build_skill_callback_url(
        "https://example.com",
        "/api/v1/skills/learning-callback",
        "task-1",
        "inst-1",
        "learn",
    )

    assert "instance_id=inst-1" in url
    assert "sig=" in url


def test_get_staffos_webhook_base_url_prefers_dedicated_setting():
    class DummySettings:
        STAFFOS_WEBHOOK_BASE_URL = "http://callback.internal/"
        STAFFOS_HOST = "https://public.example.com"
        AGENT_API_BASE_URL = "http://backend:4510/api/v1"

    assert get_staffos_webhook_base_url(DummySettings()) == "http://callback.internal"


def test_get_staffos_webhook_base_url_falls_back_to_agent_api_base():
    class DummySettings:
        STAFFOS_WEBHOOK_BASE_URL = ""
        STAFFOS_HOST = ""
        AGENT_API_BASE_URL = "http://backend:4510/api/v1/"

    assert get_staffos_webhook_base_url(DummySettings()) == "http://backend:4510"


def test_validate_skill_callback_auth_allows_legacy_unsigned_callback(monkeypatch):
    payload = LearningCallbackPayload(
        task_id="task-1",
        instance_id="inst-1",
        mode="learn",
        decision="learned",
    )

    monkeypatch.setattr(skills_api.settings, "ALLOW_LEGACY_SKILL_CALLBACKS", True)

    skills_api._validate_skill_callback_auth(payload, "learn", None, None)


def test_validate_skill_callback_auth_rejects_missing_partial_signature(monkeypatch):
    payload = LearningCallbackPayload(
        task_id="task-1",
        instance_id="inst-1",
        mode="learn",
        decision="learned",
    )

    monkeypatch.setattr(skills_api.settings, "ALLOW_LEGACY_SKILL_CALLBACKS", True)

    with pytest.raises(BadRequestError, match="回调签名参数不完整"):
        skills_api._validate_skill_callback_auth(payload, "learn", "sig", None)


def test_validate_skill_callback_auth_rejects_legacy_callback_when_disabled(monkeypatch):
    payload = LearningCallbackPayload(
        task_id="task-1",
        instance_id="inst-1",
        mode="learn",
        decision="learned",
    )

    monkeypatch.setattr(skills_api.settings, "ALLOW_LEGACY_SKILL_CALLBACKS", False)

    with pytest.raises(BadRequestError, match="缺少回调签名参数"):
        skills_api._validate_skill_callback_auth(payload, "learn", None, None)
