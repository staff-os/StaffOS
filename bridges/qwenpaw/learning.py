"""QwenPaw bridge handler for StaffOS skill ``learning.task`` frames.

The platform pushes three task modes over the tunnel (``learn`` / ``create`` /
``forget``); each carries a ``callback_url`` the bridge must POST a decision to.

Unlike the Hermes bridge — which drives an OpenAI-compatible completion to
synthesise a personalised SKILL.md — QwenPaw has no offline completion endpoint
exposed to the bridge, and its native three-layer memory (scroll + verbatim
history + ReMe) already personalises skill usage at runtime. So the bridge takes
the deterministic path the platform already supports:

* ``learn``  -> ``direct_install``: the platform installs the raw skill via the
  QwenPawSkillInstallAdapter (writes SKILL.md + enables it in the manifest).
* ``forget`` -> ``forgotten``: the platform removes the skill via the adapter.
* ``create`` -> ``failed``: online skill authoring needs an LLM the bridge does
  not drive; fail cleanly instead of stranding the task.

This keeps every skill operation terminating and correct; LLM-based offline deep
learning can be layered on later once a QwenPaw model-invocation path is
validated against a live instance.
"""

from __future__ import annotations

import logging
import os
from typing import Any

logger = logging.getLogger("qwenpaw_staffos_bridge.learning")

_CALLBACK_RETRY_DELAYS = (1.0, 3.0, 8.0)


def build_learning_result(task: dict[str, Any], instance_id: str) -> dict[str, Any]:
    """Map one learning task to the callback result the platform expects."""
    mode = str(task.get("mode") or "learn")
    resolved_instance = (
        instance_id
        or str(task.get("instance_id") or "")
        or os.environ.get("STAFFOS_INSTANCE_ID", "")
    )
    result: dict[str, Any] = {
        "task_id": str(task.get("task_id") or ""),
        "instance_id": resolved_instance,
        "mode": mode,
    }
    if mode == "forget":
        result["decision"] = "forgotten"
    elif mode == "create":
        result["decision"] = "failed"
        result["reason"] = "QwenPaw 引擎暂不支持在线技能创作"
    else:
        # learn (and any unknown mode): install the skill as-is.
        result["decision"] = "direct_install"
    return result


async def process_learning_task(task: dict[str, Any], *, instance_id: str) -> None:
    """Handle one ``learning.task`` frame: decide, then POST the callback."""
    callback_url = str(task.get("callback_url") or "")
    if not callback_url:
        logger.warning("QwenPaw learning task missing callback_url; dropping")
        return
    result = build_learning_result(task, instance_id)
    logger.info(
        "QwenPaw learning task %s mode=%s -> decision=%s",
        result.get("task_id"), result.get("mode"), result.get("decision"),
    )
    await post_learning_callback(callback_url, result)


async def post_learning_callback(callback_url: str, result: dict[str, Any]) -> None:
    """POST the decision with bounded retries (ported from the Hermes bridge)."""
    import asyncio

    import httpx

    last_error: Exception | None = None
    attempts = len(_CALLBACK_RETRY_DELAYS) + 1
    async with httpx.AsyncClient(timeout=60) as http:
        for attempt in range(1, attempts + 1):
            try:
                response = await http.post(
                    callback_url,
                    headers={"Content-Type": "application/json"},
                    json=result,
                )
                if response.status_code < 400:
                    return
                error = RuntimeError(
                    f"Learning callback failed: HTTP {response.status_code} "
                    f"{response.text[:300]}",
                )
                if response.status_code != 429 and response.status_code < 500:
                    raise error
                last_error = error
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc

            if attempt < attempts:
                logger.warning(
                    "QwenPaw learning callback attempt %d/%d failed: %s",
                    attempt, attempts, last_error,
                )
                await asyncio.sleep(_CALLBACK_RETRY_DELAYS[attempt - 1])

    raise RuntimeError(
        f"Learning callback failed after {attempts} attempts: {last_error}",
    ) from last_error
