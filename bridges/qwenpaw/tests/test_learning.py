from __future__ import annotations

import asyncio
import importlib
import sys

import pytest

MODULE_NAME = "plugin_staffos"


def _run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


@pytest.fixture()
def learning_module(plugin_module):
    return importlib.import_module(f"{MODULE_NAME}.learning")


# ── decision mapping ─────────────────────────────────────────────────


def test_learn_maps_to_direct_install(learning_module):
    result = learning_module.build_learning_result(
        {"task_id": "t-1", "mode": "learn"}, "inst-1",
    )
    assert result == {
        "task_id": "t-1",
        "instance_id": "inst-1",
        "mode": "learn",
        "decision": "direct_install",
    }


def test_forget_maps_to_forgotten(learning_module):
    result = learning_module.build_learning_result(
        {"task_id": "t-2", "mode": "forget"}, "inst-1",
    )
    assert result["decision"] == "forgotten"
    assert "reason" not in result


def test_create_fails_cleanly_with_reason(learning_module):
    result = learning_module.build_learning_result(
        {"task_id": "t-3", "mode": "create"}, "inst-1",
    )
    assert result["decision"] == "failed"
    assert result["reason"]


def test_unknown_mode_defaults_to_direct_install(learning_module):
    result = learning_module.build_learning_result(
        {"task_id": "t-4", "mode": "mystery"}, "inst-1",
    )
    assert result["decision"] == "direct_install"
    assert result["mode"] == "mystery"


def test_instance_id_falls_back_to_task_and_env(learning_module, monkeypatch):
    monkeypatch.delenv("STAFFOS_INSTANCE_ID", raising=False)
    monkeypatch.delenv("STAFFOS_INSTANCE_ID", raising=False)
    from_task = learning_module.build_learning_result(
        {"task_id": "t-5", "mode": "learn", "instance_id": "from-task"}, "",
    )
    assert from_task["instance_id"] == "from-task"

    monkeypatch.setenv("STAFFOS_INSTANCE_ID", "from-env")
    from_env = learning_module.build_learning_result(
        {"task_id": "t-6", "mode": "learn"}, "",
    )
    assert from_env["instance_id"] == "from-env"


# ── callback dispatch ────────────────────────────────────────────────


def test_process_task_posts_callback(learning_module, monkeypatch):
    posted: list[tuple[str, dict]] = []

    async def _fake_post(url, result):
        posted.append((url, result))

    monkeypatch.setattr(learning_module, "post_learning_callback", _fake_post)
    _run(learning_module.process_learning_task(
        {"task_id": "t-7", "mode": "forget", "callback_url": "http://cb/x"},
        instance_id="inst-9",
    ))

    assert len(posted) == 1
    url, result = posted[0]
    assert url == "http://cb/x"
    assert result["decision"] == "forgotten"
    assert result["instance_id"] == "inst-9"


def test_process_task_without_callback_url_is_dropped(learning_module, monkeypatch):
    called = False

    async def _fake_post(url, result):
        nonlocal called
        called = True

    monkeypatch.setattr(learning_module, "post_learning_callback", _fake_post)
    _run(learning_module.process_learning_task(
        {"task_id": "t-8", "mode": "learn"}, instance_id="inst-9",
    ))
    assert called is False
