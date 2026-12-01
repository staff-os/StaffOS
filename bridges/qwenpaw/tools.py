"""StaffOS workspace tools for the QwenPaw agent.

Faithful port of the ``staffos_*`` tools from the Hermes bridge
(``hermes_staffos_bridge.plugin``) plus ``staffos_knowledge`` from the
OpenClaw channel plugin, re-shaped for QwenPaw/AgentScope:

* Each public ``staffos_*`` coroutine is a typed, docstring-documented tool
  whose JSON schema AgentScope generates from the signature. It returns a
  ``ToolResponse`` wrapping a single JSON ``TextBlock``.
* The HTTP business logic (endpoints, request bodies, and response handling) is preserved
  verbatim in the internal ``_run_*`` coroutines so behaviour matches Hermes.

Workspace context — limitation
-------------------------------
Hermes resolves ``workspace_id`` per tool call from the Hermes session
(``workspace:<id>``) via a ``pre_tool_call`` hook. QwenPaw's plugin tool API
exposes no such per-call session context, so these tools resolve the workspace
from the ``STAFFOS_WORKSPACE_ID`` environment variable. That means a QwenPaw
instance drives collaboration for a single workspace; multi-workspace fan-out is
not supported until QwenPaw surfaces the active session to tools.

All connection settings are read from ``STAFFOS_*`` env vars, identical to the
Hermes bridge (``STAFFOS_API_URL`` / ``STAFFOS_TOKEN`` /
``STAFFOS_INSTANCE_ID`` / ``STAFFOS_WORKSPACE_ID``).
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("qwenpaw_staffos_bridge.tools")

_DEFAULT_API_URL = "http://localhost:4510/api/v1"
_WORKSPACE_SESSION_PREFIX = "workspace:"


@dataclass(slots=True)
class ToolConfig:
    api_url: str
    token: str
    workspace_id: str
    instance_id: str
    workspace_root: Path


# ── config / http ────────────────────────────────────────────────────


def _resolve_tool_config() -> ToolConfig:
    api_url = str(
        os.environ.get("STAFFOS_API_URL")
        or _DEFAULT_API_URL
    ).rstrip("/")
    token = str(os.environ.get("STAFFOS_TOKEN") or "")
    instance_id = str(
        os.environ.get("STAFFOS_INSTANCE_ID") or ""
    )
    workspace_id = _resolve_workspace_id()
    workspace_root = Path(
        os.environ.get("STAFFOS_WORKSPACE_ROOT")
        or Path.cwd()
    )
    return ToolConfig(
        api_url=api_url,
        token=token,
        workspace_id=workspace_id,
        instance_id=instance_id,
        workspace_root=workspace_root,
    )


def _resolve_workspace_id() -> str:
    raw = str(
        os.environ.get("STAFFOS_WORKSPACE_ID") or ""
    )
    if raw.startswith(_WORKSPACE_SESSION_PREFIX):
        return raw[len(_WORKSPACE_SESSION_PREFIX):]
    return raw


async def _api_fetch(
    cfg: ToolConfig,
    path: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
) -> Any:
    import httpx

    url = f"{cfg.api_url}{path}"
    headers = {"Content-Type": "application/json"}
    if cfg.token:
        headers["Authorization"] = f"Bearer {cfg.token}"

    try:
        async with httpx.AsyncClient(timeout=30) as http:
            resp = await http.request(method, url, headers=headers, json=body)
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        return {"error": True, "message": f"Network error: {exc}"}

    if resp.status_code >= 400:
        return {"error": True, "status": resp.status_code, "message": resp.text or resp.reason_phrase}
    try:
        return resp.json()
    except (json.JSONDecodeError, ValueError):
        return {"error": True, "message": "Response is not valid JSON"}


async def _bb_api_fetch(
    cfg: ToolConfig,
    path: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
) -> Any:
    result = await _api_fetch(cfg, path, method=method, body=body)
    if isinstance(result, dict) and result.get("status") == 403:
        try:
            parsed = json.loads(str(result.get("message") or "{}"))
        except json.JSONDecodeError:
            parsed = {}
        detail = parsed.get("detail") if isinstance(parsed, dict) else None
        message_key = detail.get("message_key", "") if isinstance(detail, dict) else ""
        if isinstance(message_key, str) and message_key.startswith("errors.topology."):
            return {
                "error": "topology_unreachable",
                "message": (
                    "This request could not access the workspace blackboard."
                ),
            }
    return result


# ── shared helpers ───────────────────────────────────────────────────


def _json_result(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _missing_workspace_payload() -> dict[str, Any]:
    return {
        "error": True,
        "message": (
            "Workspace context is missing. Set STAFFOS_WORKSPACE_ID in the environment "
            "so QwenPaw knows which workspace to operate on."
        ),
    }


def _missing_instance_payload() -> dict[str, Any]:
    return {
        "error": True,
        "message": "STAFFOS_INSTANCE_ID is not configured for this QwenPaw runtime.",
    }


def _filtered_body(args: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: args[key] for key in keys if key in args and args[key] is not None}


def _compact(args: dict[str, Any]) -> dict[str, Any]:
    """Drop ``None`` values so absent optional params mirror Hermes semantics."""
    return {k: v for k, v in args.items() if v is not None}


def _mkdir_body_from_path(path: str) -> dict[str, str]:
    normalized = path.strip()
    if not normalized:
        return {"error": "'path' is required for mkdir."}
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    normalized = normalized.rstrip("/")
    if not normalized or normalized == "/":
        return {"error": "'path' must include a directory name for mkdir."}
    if ".." in normalized.split("/"):
        return {"error": "'path' must not contain '..'."}

    parent_path, name = normalized.rsplit("/", 1)
    if not name:
        return {"error": "'path' must include a directory name for mkdir."}
    parent_path = "/" if parent_path in {"", "/"} else f"{parent_path}/"
    return {"parent_path": parent_path, "name": name}


def _normalize_file_upload_result(result: Any) -> Any:
    if not isinstance(result, dict):
        return result
    data = result.get("data")
    if not isinstance(data, dict):
        return result

    file_id = data.get("id") or data.get("file_id")
    if file_id and "file_id" not in data:
        data = dict(data)
        data["file_id"] = file_id
    if data.get("name") and "filename" not in data:
        data = dict(data)
        data["filename"] = data["name"]
    if data is not result.get("data"):
        result = dict(result)
        result["data"] = data
    return result


def _parse_content_disposition_filename(header: str | None) -> str | None:
    if not header:
        return None
    utf8_match = re.search(r"filename\*=UTF-8''([^;]+)", header, re.IGNORECASE)
    if utf8_match:
        return urllib.parse.unquote(utf8_match.group(1))
    match = re.search(r'filename="?([^";\\n]+)"?', header, re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return None


def _sanitize_download_filename(filename: str) -> str:
    safe_name = filename.replace("\\", "/").split("/")[-1].strip()
    safe_name = re.sub(r"[\x00-\x1f\x7f]", "", safe_name)
    safe_name = safe_name.strip(". ")
    return safe_name or "unnamed"


def _resolve_unique_file_path(directory: Path, filename: str) -> Path:
    base_dir = directory.resolve()
    candidate = (base_dir / _sanitize_download_filename(filename)).resolve()
    if not candidate.is_relative_to(base_dir):
        raise ValueError("download path escapes uploads directory")
    stem = candidate.stem
    suffix = candidate.suffix
    counter = 0
    while candidate.exists():
        counter += 1
        candidate = (base_dir / f"{stem}({counter}){suffix}").resolve()
        if not candidate.is_relative_to(base_dir):
            raise ValueError("download path escapes uploads directory")
    return candidate


def _wrap(text: str) -> Any:
    """Wrap a JSON string into an AgentScope ``ToolResponse`` (lazy import)."""
    from agentscope.message import TextBlock
    from agentscope.tool import ToolResponse

    return ToolResponse(content=[TextBlock(type="text", text=text)])


# ── tool cores (behaviour parity with Hermes) ────────────────────────


async def _run_blackboard(cfg: ToolConfig, args: dict[str, Any]) -> str:
    if not cfg.workspace_id:
        return _json_result(_missing_workspace_payload())
    action = str(args.get("action") or "")
    ws = cfg.workspace_id
    if action == "get_blackboard":
        return _json_result(await _bb_api_fetch(cfg, f"/workspaces/{ws}/blackboard"))
    if action == "update_blackboard":
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard", method="PUT",
            body={"content": args.get("content")},
        ))
    if action == "patch_section":
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/sections", method="PATCH",
            body={"section": args.get("section"), "content": args.get("content")},
        ))
    if action == "list_tasks":
        suffix = ""
        if args.get("filter_status"):
            suffix = "?" + urllib.parse.urlencode({"status": str(args["filter_status"])})
        return _json_result(await _bb_api_fetch(cfg, f"/workspaces/{ws}/blackboard/tasks{suffix}"))
    if action == "create_task":
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/tasks", method="POST",
            body={
                "title": args.get("title"),
                "description": args.get("description"),
                "priority": args.get("priority"),
                "assignee_id": args.get("assignee_id"),
                "estimated_value": args.get("estimated_value"),
            },
        ))
    if action == "update_task":
        body = _filtered_body(
            args, "status", "description", "title", "priority", "assignee_id",
            "actual_value", "token_cost", "blocker_reason", "estimated_value",
        )
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/tasks/{args.get('task_id')}", method="PUT", body=body,
        ))
    if action == "list_objectives":
        return _json_result(await _bb_api_fetch(cfg, f"/workspaces/{ws}/blackboard/objectives"))
    if action == "create_objective":
        body = {"title": args.get("title")}
        body.update(_filtered_body(args, "description", "obj_type", "parent_id"))
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/objectives", method="POST", body=body,
        ))
    if action == "update_objective":
        body = _filtered_body(args, "title", "description", "progress", "obj_type", "parent_id")
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/objectives/{args.get('objective_id')}",
            method="PUT", body=body,
        ))
    if action == "list_posts":
        suffix = ""
        if args.get("page") is not None:
            suffix = "?" + urllib.parse.urlencode({"page": str(args["page"])})
        return _json_result(await _bb_api_fetch(cfg, f"/workspaces/{ws}/blackboard/posts{suffix}"))
    if action == "create_post":
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/posts", method="POST",
            body={"title": args.get("title"), "content": args.get("content")},
        ))
    if action == "get_post":
        return _json_result(await _bb_api_fetch(cfg, f"/workspaces/{ws}/blackboard/posts/{args.get('post_id')}"))
    if action == "reply_post":
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/posts/{args.get('post_id')}/replies",
            method="POST", body={"content": args.get("content")},
        ))
    if action == "update_post":
        body = _filtered_body(args, "title", "content")
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/posts/{args.get('post_id')}", method="PUT", body=body,
        ))
    if action == "delete_post":
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/posts/{args.get('post_id')}", method="DELETE",
        ))
    if action == "pin_post":
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/posts/{args.get('post_id')}/pin", method="POST",
        ))
    if action == "unpin_post":
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/posts/{args.get('post_id')}/pin", method="DELETE",
        ))
    return _json_result({"error": f"Unknown action: {action}"})


async def _run_topology(cfg: ToolConfig, args: dict[str, Any]) -> str:
    if not cfg.workspace_id:
        return _json_result(_missing_workspace_payload())
    action = str(args.get("action") or "")
    ws = cfg.workspace_id
    if action == "get_topology":
        return _json_result(await _api_fetch(cfg, f"/workspaces/{ws}/topology"))
    if action == "get_members":
        return _json_result(await _api_fetch(cfg, f"/workspaces/{ws}/members"))
    if action == "get_my_neighbors":
        topo = await _api_fetch(cfg, f"/workspaces/{ws}/topology")
        if isinstance(topo, dict) and topo.get("error"):
            return _json_result(topo)

        data = topo.get("data") if isinstance(topo, dict) else None
        nodes = data.get("nodes", []) if isinstance(data, dict) else []
        edges = data.get("edges", []) if isinstance(data, dict) else []
        my_id = str(args.get("my_instance_id") or cfg.instance_id or "")
        if not my_id:
            return _json_result(_missing_instance_payload())

        my_node = next(
            (node for node in nodes if isinstance(node, dict) and node.get("entity_id") == my_id),
            None,
        )
        if not my_node:
            return _json_result({"error": "Node not found for this instance"})

        adjacency: dict[str, list[str]] = {}
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            a = f"{edge.get('a_q')},{edge.get('a_r')}"
            b = f"{edge.get('b_q')},{edge.get('b_r')}"
            adjacency.setdefault(a, []).append(b)
            adjacency.setdefault(b, []).append(a)

        node_map = {
            f"{node.get('hex_q')},{node.get('hex_r')}": node
            for node in nodes
            if isinstance(node, dict)
        }
        start = f"{my_node.get('hex_q')},{my_node.get('hex_r')}"
        visited = {start}
        queue = [start]
        reachable: list[dict[str, Any]] = []
        while queue:
            cur = queue.pop(0)
            for neighbor in adjacency.get(cur, []):
                if neighbor in visited:
                    continue
                visited.add(neighbor)
                node = node_map.get(neighbor)
                if not isinstance(node, dict):
                    continue
                node_type = node.get("node_type")
                if node_type in {"agent", "human"}:
                    reachable.append(node)
                elif node_type == "corridor":
                    queue.append(neighbor)
                elif node_type == "blackboard":
                    reachable.append(node)
                    queue.append(neighbor)
        return _json_result(reachable)
    return _json_result({"error": f"Unknown action: {action}"})


async def _run_collaboration(cfg: ToolConfig, args: dict[str, Any]) -> str:
    if not cfg.workspace_id:
        return _json_result(_missing_workspace_payload())
    if not cfg.instance_id:
        return _json_result(_missing_instance_payload())
    action = str(args.get("action") or "")
    ws = cfg.workspace_id
    if action == "send_message":
        target = str(args.get("target") or "")
        text = str(args.get("text") or "")
        if not target or not text:
            return _json_result({"error": "Both 'target' and 'text' are required."})
        if not target.startswith("agent:") and not target.startswith("human:"):
            target = f"agent:{target}"
        return _json_result(await _api_fetch(
            cfg, f"/workspaces/{ws}/collaboration/send", method="POST",
            body={
                "target": target,
                "text": text,
                "depth": int(args.get("depth") or 0),
                "conversation_id": args.get("conversation_id"),
            },
        ))
    if action == "get_timeline":
        params: dict[str, str] = {"limit": str(min(int(args.get("limit") or 50), 200))}
        since = args.get("since")
        if since:
            params["since"] = str(since)
        query = urllib.parse.urlencode(params)
        return _json_result(await _api_fetch(cfg, f"/workspaces/{ws}/collaboration-timeline?{query}"))
    if action == "get_my_messages":
        limit = str(min(int(args.get("limit") or 50), 200))
        return _json_result(await _api_fetch(
            cfg, f"/workspaces/{ws}/agents/{cfg.instance_id}/collaboration-messages?limit={limit}",
        ))
    return _json_result({"error": f"Unknown action: {action}"})


async def _run_shared_files(cfg: ToolConfig, args: dict[str, Any]) -> str:
    if not cfg.workspace_id:
        return _json_result(_missing_workspace_payload())
    action = str(args.get("action") or "")
    ws = cfg.workspace_id
    if action == "list":
        parent_path = str(args.get("parent_path") or "/")
        query = urllib.parse.urlencode({"parent_path": parent_path})
        return _json_result(await _bb_api_fetch(cfg, f"/workspaces/{ws}/blackboard/files?{query}"))
    if action == "upload":
        filename = str(args.get("filename") or "untitled.txt")
        content = str(args.get("content") or "")
        parent_path = str(args.get("parent_path") or "/")
        content_type = str(args.get("content_type") or "text/plain")
        result = await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/files/upload", method="POST",
            body={
                "filename": filename,
                "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
                "parent_path": parent_path,
                "content_type": content_type,
            },
        )
        return _json_result(_normalize_file_upload_result(result))
    if action == "mkdir":
        path = str(args.get("path") or "")
        if not path:
            return _json_result({"error": "'path' is required for mkdir."})
        mkdir_body = _mkdir_body_from_path(path)
        if "error" in mkdir_body:
            return _json_result(mkdir_body)
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/files/mkdir", method="POST", body=mkdir_body,
        ))
    if action == "read":
        file_id = str(args.get("file_id") or "")
        if not file_id:
            return _json_result({"error": "'file_id' is required for read."})
        return _json_result(await _bb_api_fetch(cfg, f"/workspaces/{ws}/blackboard/files/{file_id}/content"))
    if action == "delete":
        file_id = str(args.get("file_id") or "")
        if not file_id:
            return _json_result({"error": "'file_id' is required for delete."})
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/files/{file_id}", method="DELETE",
        ))
    if action == "copy":
        file_id = str(args.get("file_id") or "")
        if not file_id:
            return _json_result({"error": "'file_id' is required for copy."})
        body = _filtered_body(args, "target_parent_path", "target_filename")
        return _json_result(await _bb_api_fetch(
            cfg, f"/workspaces/{ws}/blackboard/files/{file_id}/copy", method="POST", body=body,
        ))
    return _json_result({"error": f"Unknown action: {action}"})


async def _run_performance(cfg: ToolConfig, args: dict[str, Any]) -> str:
    if not cfg.workspace_id:
        return _json_result(_missing_workspace_payload())
    action = str(args.get("action") or "")
    ws = cfg.workspace_id
    instance_id = str(args.get("my_instance_id") or cfg.instance_id or "")
    if action == "get_my_performance":
        if not instance_id:
            return _json_result(_missing_instance_payload())
        query = urllib.parse.urlencode({"instance_id": instance_id})
        return _json_result(await _api_fetch(cfg, f"/workspaces/{ws}/performance?{query}"))
    if action == "get_team_performance":
        return _json_result(await _api_fetch(cfg, f"/workspaces/{ws}/performance"))
    if action == "collect_performance":
        return _json_result(await _api_fetch(cfg, f"/workspaces/{ws}/performance/collect", method="POST"))
    return _json_result({"error": f"Unknown action: {action}"})


async def _run_proposals(cfg: ToolConfig, args: dict[str, Any]) -> str:
    if not cfg.workspace_id:
        return _json_result(_missing_workspace_payload())
    action = str(args.get("action") or "")
    agent_id = str(cfg.instance_id or "")
    if action in {"submit_approval_request", "check_trust_policy", "list_my_decisions"} and not agent_id:
        return _json_result(_missing_instance_payload())
    ws = cfg.workspace_id
    if action == "submit_approval_request":
        return _json_result(await _api_fetch(
            cfg, "/workspaces/approval-requests", method="POST",
            body={
                "workspace_id": ws,
                "agent_instance_id": agent_id,
                "action_type": args.get("action_type"),
                "proposal": args.get("proposal"),
                "context_summary": args.get("context_summary"),
            },
        ))
    if action == "check_trust_policy":
        query = urllib.parse.urlencode({
            "workspace_id": ws,
            "agent_instance_id": agent_id,
            "action_type": str(args.get("action_type") or ""),
        })
        return _json_result(await _api_fetch(cfg, f"/workspaces/trust-policies/check?{query}"))
    if action == "list_my_decisions":
        query = urllib.parse.urlencode({"agent_id": agent_id})
        return _json_result(await _api_fetch(cfg, f"/workspaces/{ws}/decision-records?{query}"))
    return _json_result({"error": f"Unknown action: {action}"})


async def _run_gene_discovery(cfg: ToolConfig, args: dict[str, Any]) -> str:
    action = str(args.get("action") or "")
    if action == "search_genes":
        query = urllib.parse.urlencode(_filtered_body(args, "keyword", "category"))
        suffix = f"?{query}" if query else ""
        return _json_result(await _api_fetch(cfg, f"/skills{suffix}"))
    if action == "get_gene_detail":
        return _json_result(await _api_fetch(cfg, f"/skills/{args.get('skill_id')}"))
    if action == "request_gene_learning":
        if not cfg.instance_id:
            return _json_result(_missing_instance_payload())
        return _json_result(await _api_fetch(
            cfg, f"/instances/{cfg.instance_id}/skills/install", method="POST",
            body={"skill_slug": args.get("skill_slug")},
        ))
    return _json_result({"error": f"Unknown action: {action}"})


async def _run_file_download(cfg: ToolConfig, args: dict[str, Any]) -> str:
    import httpx

    if not cfg.workspace_id:
        return _json_result(_missing_workspace_payload())
    file_id = str(args.get("file_id") or "")
    if not file_id:
        return _json_result({"error": "file_id is required"})

    headers = {}
    if cfg.token:
        headers["Authorization"] = f"Bearer {cfg.token}"
    url = (
        f"{cfg.api_url}/workspaces/{cfg.workspace_id}/files/"
        f"{urllib.parse.quote(file_id, safe='')}/download"
    )
    try:
        async with httpx.AsyncClient(timeout=60) as http:
            resp = await http.get(url, headers=headers)
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        return _json_result({"error": f"Network error: {exc}"})

    if resp.status_code >= 400:
        if resp.status_code == 404:
            return _json_result({"error": "File not found or has been deleted."})
        if resp.status_code == 403:
            return _json_result({"error": "No permission to access this file."})
        return _json_result(
            {"error": f"Download failed (HTTP {resp.status_code}): {resp.text or resp.reason_phrase}"}
        )

    payload = resp.content
    content_type = resp.headers.get("Content-Type", "application/octet-stream")
    original_name = _parse_content_disposition_filename(resp.headers.get("Content-Disposition")) or "unnamed"

    save_name = _sanitize_download_filename(str(args.get("save_as") or original_name))
    uploads_dir = cfg.workspace_root / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    local_path = _resolve_unique_file_path(uploads_dir, save_name)
    local_path.write_bytes(payload)

    return _json_result({
        "path": str(local_path),
        "name": save_name,
        "size": len(payload),
        "content_type": content_type,
    })


async def _run_chat_history(cfg: ToolConfig, args: dict[str, Any]) -> str:
    if not cfg.workspace_id:
        return _json_result(_missing_workspace_payload())
    params: dict[str, str] = {"limit": str(min(int(args.get("limit") or 20), 100))}
    for key in ("q", "from_at", "to_at"):
        value = args.get(key)
        if value:
            params[key] = str(value)
    query = urllib.parse.urlencode(params)
    return _json_result(await _api_fetch(cfg, f"/workspaces/{cfg.workspace_id}/messages?{query}"))


async def _run_knowledge(cfg: ToolConfig, args: dict[str, Any]) -> str:
    action = str(args.get("action") or "")
    if action == "list_kbs":
        return _json_result(await _api_fetch(cfg, "/knowledge-bases"))
    if action == "get_kb":
        kb_id = str(args.get("kb_id") or "")
        if not kb_id:
            return _json_result({"error": "kb_id is required"})
        return _json_result(await _api_fetch(cfg, f"/knowledge-bases/{urllib.parse.quote(kb_id, safe='')}"))
    if action == "search":
        kb_id = str(args.get("kb_id") or "")
        q = str(args.get("q") or "")
        if not kb_id:
            return _json_result({"error": "kb_id is required"})
        if not q.strip():
            return _json_result({"error": "q is required"})
        limit = min(int(args.get("limit") or 20), 100)
        params = urllib.parse.urlencode({"q": q, "limit": str(limit)})
        return _json_result(
            await _api_fetch(cfg, f"/knowledge-bases/{urllib.parse.quote(kb_id, safe='')}/search?{params}")
        )
    if action == "list_documents":
        kb_id = str(args.get("kb_id") or "")
        if not kb_id:
            return _json_result({"error": "kb_id is required"})
        page = max(1, int(args.get("page") or 1))
        page_size = min(int(args.get("limit") or 50), 200)
        params = urllib.parse.urlencode({"page": str(page), "page_size": str(page_size)})
        return _json_result(
            await _api_fetch(cfg, f"/knowledge-bases/{urllib.parse.quote(kb_id, safe='')}/documents?{params}")
        )
    if action == "get_document":
        kb_id = str(args.get("kb_id") or "")
        doc_id = str(args.get("document_id") or "")
        if not kb_id:
            return _json_result({"error": "kb_id is required"})
        if not doc_id:
            return _json_result({"error": "document_id is required"})
        return _json_result(
            await _api_fetch(
                cfg,
                f"/knowledge-bases/{urllib.parse.quote(kb_id, safe='')}/documents/{urllib.parse.quote(doc_id, safe='')}",
            )
        )
    return _json_result({"error": f"Unknown action: {action}"})


# ── public tools (AgentScope schema generated from signatures) ───────


async def staffos_blackboard(
    action: str,
    title: str | None = None,
    description: str | None = None,
    content: str | None = None,
    section: str | None = None,
    priority: str | None = None,
    assignee_id: str | None = None,
    estimated_value: float | None = None,
    task_id: str | None = None,
    post_id: str | None = None,
    objective_id: str | None = None,
    obj_type: str | None = None,
    parent_id: str | None = None,
    progress: float | None = None,
    status: str | None = None,
    actual_value: float | None = None,
    token_cost: float | None = None,
    blocker_reason: str | None = None,
    filter_status: str | None = None,
    page: int | None = None,
) -> Any:
    """Workspace blackboard operations: content, tasks, objectives, and BBS discussion posts.

    Args:
        action (`str`): Which blackboard operation to perform. One of get_blackboard,
            update_blackboard, patch_section, list_tasks, create_task, update_task,
            list_objectives, create_objective, update_objective, list_posts, create_post,
            get_post, reply_post, update_post, delete_post, pin_post, unpin_post.
        title (`str | None`): Task/post/objective title.
        description (`str | None`): Task/objective description.
        content (`str | None`): Markdown content for blackboard and BBS write actions.
        section (`str | None`): patch_section: section heading to update.
        priority (`str | None`): create_task/update_task priority (urgent/high/medium/low).
        assignee_id (`str | None`): create_task: assign to agent instance ID.
        estimated_value (`float | None`): create_task: estimated monetary value.
        task_id (`str | None`): update_task: target task ID.
        post_id (`str | None`): Target post ID for post operations.
        objective_id (`str | None`): update_objective: target objective ID.
        obj_type (`str | None`): Objective type.
        parent_id (`str | None`): Parent objective ID.
        progress (`float | None`): update_objective: progress 0.0 ~ 1.0.
        status (`str | None`): update_task: new status (pending/in_progress/done/blocked/failed).
        actual_value (`float | None`): update_task: actual output value.
        token_cost (`float | None`): update_task: tokens consumed.
        blocker_reason (`str | None`): update_task: reason when blocked.
        filter_status (`str | None`): list_tasks: optional status filter.
        page (`int | None`): list_posts: page number.
    """
    args = _compact({
        "action": action, "title": title, "description": description, "content": content,
        "section": section, "priority": priority, "assignee_id": assignee_id,
        "estimated_value": estimated_value, "task_id": task_id, "post_id": post_id,
        "objective_id": objective_id, "obj_type": obj_type, "parent_id": parent_id,
        "progress": progress, "status": status, "actual_value": actual_value,
        "token_cost": token_cost, "blocker_reason": blocker_reason,
        "filter_status": filter_status, "page": page,
    })
    return _wrap(await _run_blackboard(_resolve_tool_config(), args))


async def staffos_topology(action: str, my_instance_id: str | None = None) -> Any:
    """Read workspace membership and routing data from compatible servers.

    Args:
        action (`str`): One of get_topology, get_members, get_my_neighbors.
        my_instance_id (`str | None`): Optional override of the current instance ID.
    """
    args = _compact({"action": action, "my_instance_id": my_instance_id})
    return _wrap(await _run_topology(_resolve_tool_config(), args))


async def staffos_collaboration(
    action: str,
    target: str | None = None,
    text: str | None = None,
    depth: int | None = None,
    conversation_id: str | None = None,
    limit: int | None = None,
    since: str | None = None,
) -> Any:
    """Send messages to other agents/humans and query the collaboration timeline.

    Args:
        action (`str`): One of send_message, get_timeline, get_my_messages.
        target (`str | None`): send_message target, 'agent:<name>' or 'human:<name>'.
        text (`str | None`): send_message: message content.
        depth (`int | None`): send_message: collaboration chain depth (default 0).
        conversation_id (`str | None`): send_message: optional conversation to continue.
        limit (`int | None`): get_timeline/get_my_messages: max results (default 50).
        since (`str | None`): get_timeline: ISO 8601 timestamp filter.
    """
    args = _compact({
        "action": action, "target": target, "text": text, "depth": depth,
        "conversation_id": conversation_id, "limit": limit, "since": since,
    })
    return _wrap(await _run_collaboration(_resolve_tool_config(), args))


async def staffos_shared_files(
    action: str,
    parent_path: str | None = None,
    filename: str | None = None,
    content: str | None = None,
    content_type: str | None = None,
    path: str | None = None,
    file_id: str | None = None,
    target_parent_path: str | None = None,
    target_filename: str | None = None,
) -> Any:
    """Manage shared files on the workspace blackboard (visible to all members).

    Args:
        action (`str`): One of list, upload, read, delete, mkdir, copy.
        parent_path (`str | None`): list/upload: parent directory path (default '/').
        filename (`str | None`): upload: filename to create.
        content (`str | None`): upload: text content of the file.
        content_type (`str | None`): upload: MIME type (default 'text/plain').
        path (`str | None`): mkdir: directory path to create.
        file_id (`str | None`): read/delete/copy: target file ID.
        target_parent_path (`str | None`): copy: destination parent path.
        target_filename (`str | None`): copy: destination filename.
    """
    args = _compact({
        "action": action, "parent_path": parent_path, "filename": filename,
        "content": content, "content_type": content_type, "path": path,
        "file_id": file_id, "target_parent_path": target_parent_path,
        "target_filename": target_filename,
    })
    return _wrap(await _run_shared_files(_resolve_tool_config(), args))


async def staffos_performance(action: str, my_instance_id: str | None = None) -> Any:
    """Read performance metrics: own performance, team comparison, or trigger collection.

    Args:
        action (`str`): One of get_my_performance, get_team_performance, collect_performance.
        my_instance_id (`str | None`): Optional override of the current instance ID.
    """
    args = _compact({"action": action, "my_instance_id": my_instance_id})
    return _wrap(await _run_performance(_resolve_tool_config(), args))


async def staffos_proposals(
    action: str,
    action_type: str | None = None,
    proposal: dict | None = None,
    context_summary: str | None = None,
) -> Any:
    """Submit structured proposals and inspect trust-policy decisions.

    Args:
        action (`str`): One of submit_approval_request, check_trust_policy, list_my_decisions.
        action_type (`str | None`): Proposal action type.
        proposal (`dict | None`): Structured proposal payload.
        context_summary (`str | None`): Why the proposal is needed.
    """
    args = _compact({
        "action": action, "action_type": action_type,
        "proposal": proposal, "context_summary": context_summary,
    })
    return _wrap(await _run_proposals(_resolve_tool_config(), args))


async def staffos_gene_discovery(
    action: str,
    keyword: str | None = None,
    category: str | None = None,
    skill_id: str | None = None,
    skill_slug: str | None = None,
    reason: str | None = None,
) -> Any:
    """Search the skill market, inspect skill details, or request to learn a new skill.

    Args:
        action (`str`): One of search_genes, get_gene_detail, request_gene_learning.
        keyword (`str | None`): search_genes: keyword.
        category (`str | None`): search_genes: category filter.
        skill_id (`str | None`): get_gene_detail: skill ID.
        skill_slug (`str | None`): request_gene_learning: skill slug.
        reason (`str | None`): Optional reason for learning the skill.
    """
    args = _compact({
        "action": action, "keyword": keyword, "category": category,
        "skill_id": skill_id, "skill_slug": skill_slug, "reason": reason,
    })
    return _wrap(await _run_gene_discovery(_resolve_tool_config(), args))


async def staffos_file_download(file_id: str, save_as: str | None = None) -> Any:
    """Download a workspace attachment into the local uploads/ directory for inspection.

    Args:
        file_id (`str`): Attachment file_id to download.
        save_as (`str | None`): Optional local filename override.
    """
    args = _compact({"file_id": file_id, "save_as": save_as})
    return _wrap(await _run_file_download(_resolve_tool_config(), args))


async def staffos_chat_history(
    q: str | None = None,
    limit: int | None = None,
    from_at: str | None = None,
    to_at: str | None = None,
) -> Any:
    """Query workspace chat history with optional keyword or time-range filters.

    Args:
        q (`str | None`): Keyword search.
        limit (`int | None`): Number of messages to return (default 20, max 100).
        from_at (`str | None`): Start time in ISO 8601 format.
        to_at (`str | None`): End time in ISO 8601 format.
    """
    args = _compact({"q": q, "limit": limit, "from_at": from_at, "to_at": to_at})
    return _wrap(await _run_chat_history(_resolve_tool_config(), args))


async def staffos_knowledge(
    action: str,
    kb_id: str | None = None,
    document_id: str | None = None,
    q: str | None = None,
    limit: int | None = None,
    page: int | None = None,
) -> Any:
    """Query the organization knowledge bases (KBs) for documents, snippets and citations.

    ALWAYS call this tool BEFORE answering from your prior training or searching the public
    web when the user asks about company-specific knowledge: runbooks, policies, FAQs, design
    docs, internal procedures, product details, customer or project data, or any content that
    may have been uploaded by humans or other agents. Only fall back to a public web search
    once a KB search returned nothing relevant, and say so in your answer.

    The KBs linked to you are listed in the system prompt — take kb_id from there and call
    action=search directly. Use action=list_kbs only when that list is missing or you need to
    confirm it; never invent a kb_id.

    Args:
        action (`str`): One of list_kbs, get_kb, search, list_documents, get_document.
        kb_id (`str | None`): Required for get_kb / search / list_documents / get_document.
        document_id (`str | None`): Required for get_document.
        q (`str | None`): Search query (required when action=search). Free text; case insensitive.
        limit (`int | None`): Max results. search: default 20, max 100. list_documents: default 50, max 200.
        page (`int | None`): Page number for list_documents (default 1).
    """
    args = _compact({
        "action": action, "kb_id": kb_id, "document_id": document_id,
        "q": q, "limit": limit, "page": page,
    })
    return _wrap(await _run_knowledge(_resolve_tool_config(), args))


# ── registration ─────────────────────────────────────────────────────

# (tool_func, description) registered via api.register_tool in main.py.
TOOL_SPECS: tuple[tuple[Any, str], ...] = (
    (staffos_blackboard, "Workspace blackboard: content, tasks, objectives, BBS posts."),
    (staffos_topology, "Read workspace membership and routing data from compatible servers."),
    (staffos_collaboration, "Message other agents/humans and read the collaboration timeline."),
    (staffos_shared_files, "Manage shared files on the workspace blackboard."),
    (staffos_performance, "Read own/team performance metrics."),
    (staffos_proposals, "Submit proposals and inspect trust-policy decisions."),
    (staffos_gene_discovery, "Search skills, inspect details, or request skill learning."),
    (staffos_file_download, "Download a workspace attachment locally for inspection."),
    (staffos_chat_history, "Query workspace chat history."),
    (staffos_knowledge, "Query organization knowledge bases (KBs) for documents and snippets."),
)


def _register_tool_descriptors(api: Any) -> bool:
    """Put the tools into every workspace's ``ToolRegistry`` — the only source
    the agent's toolkit is actually built from.

    ``PluginApi.register_tool`` (qwenpaw 2.0.0b5) does two things and neither
    makes a tool callable: it sets the function on ``qwenpaw.agents.tools`` and
    writes a ``BuiltinToolConfig`` entry into ``agent.json``. The toolkit comes
    from ``QwenPawLocalWorkspace.list_tools`` -> ``workspace.plugins.tool_registry``,
    which is only ever populated by ``bootstrap_plugins(builtin_tool_funcs=...)``
    with functions that carry a ``_tool_descriptor`` *and* live under the
    ``qwenpaw.agents.tools.`` module prefix (see
    ``runtime/tool_registry.get_builtin_tool_funcs``). Plugin tools match
    neither, so they show up in the tools page yet the model never sees them —
    the agent then reports them as "not registered as an available tool".

    ``AgentMode.setup`` is the one public entry point a plugin has into that
    registry, and ``PluginApi.register_mode`` already handles fanning it out to
    existing workspaces plus hooking newly created ones. The mode keeps the base
    ``is_active`` (always ``False``) and the descriptors carry no
    ``requires_modes``, so the tools are unconditionally available and no mode
    semantics are introduced.
    """
    if not hasattr(api, "register_mode"):
        logger.warning(
            "QwenPaw plugin API lacks register_mode; StaffOS tools will be listed "
            "but not callable",
        )
        return False

    try:
        from qwenpaw.modes.base import AgentMode
        from qwenpaw.runtime.tool_registry import ToolDescriptor
    except ImportError:
        logger.warning(
            "QwenPaw mode/tool-registry API not available; StaffOS tools will be "
            "listed but not callable",
        )
        return False

    class StaffOSToolsMode(AgentMode):
        """Carrier mode whose only job is contributing the tool descriptors."""

        name = "staffos_tools"

        def tools(self) -> list[Any]:
            return [
                ToolDescriptor(
                    name=tool_func.__name__,
                    func=tool_func,
                    enabled_by_default=True,
                    async_execution=True,
                    description=description,
                )
                for tool_func, description in TOOL_SPECS
            ]

    api.register_mode(StaffOSToolsMode)
    logger.info("Scheduled %d StaffOS tool descriptors for workspace registration",
                len(TOOL_SPECS))
    return True


def register_tools(api: Any) -> int:
    """Register all StaffOS workspace tools with the QwenPaw plugin API.

    Tools are enabled by default so a freshly connected instance can collaborate
    without manual opt-in; operators can still disable individual tools in the
    QwenPaw console.
    """
    _register_tool_descriptors(api)

    count = 0
    for tool_func, description in TOOL_SPECS:
        api.register_tool(
            tool_func.__name__,
            tool_func,
            description=description,
            icon="🐾",
            enabled=True,
        )
        count += 1
    logger.info("Registered %d StaffOS workspace tools", count)
    return count
