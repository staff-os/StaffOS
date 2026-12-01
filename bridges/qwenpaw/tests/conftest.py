"""Test fixtures: stub the QwenPaw runtime and load the plugin package
the same way QwenPaw's PluginLoader does (spec_from_file_location with
``submodule_search_locations``), so relative imports are exercised."""

from __future__ import annotations

import dataclasses
import enum
import importlib
import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1]
MODULE_NAME = "plugin_staffos"


def _install_qwenpaw_stubs() -> None:
    """Provide minimal qwenpaw.* modules so channel.py imports resolve."""
    if "qwenpaw" in sys.modules:
        return

    class BaseChannel:
        channel = ""
        uses_manager_queue = True

        def __init__(self, process=None, on_reply_sent=None, **kwargs):
            self._process = process
            self._on_reply_sent = on_reply_sent
            self._enqueue = None

        def set_enqueue(self, cb):
            self._enqueue = cb

        def merge_requests(self, requests):
            # Upstream default: written for AgentRequest, silently keeps only
            # the first item when payloads are plain dicts.
            return requests[0] if requests else None

        def _resolve_stream_type(self, event):
            msg_type = getattr(event, "type", None)
            if msg_type is None:
                return "message"
            return getattr(msg_type, "value", str(msg_type))

        @staticmethod
        def _extract_text_from_event(event):
            return getattr(event, "text", "")

        def build_agent_request_from_user_content(
            self, channel_id, sender_id, session_id, content_parts, channel_meta=None,
        ):
            return SimpleNamespace(
                session_id=session_id,
                user_id=sender_id,
                input=list(content_parts),
                channel=channel_id,
            )

        async def on_event_message_completed(self, request, to_handle, event, send_meta):
            await self.send(to_handle, getattr(event, "text", ""), send_meta)

    class ContentType:
        TEXT = "text"

    class TextContent:
        def __init__(self, type, text):
            self.type = type
            self.text = text

    qwenpaw = types.ModuleType("qwenpaw")
    app = types.ModuleType("qwenpaw.app")
    channels = types.ModuleType("qwenpaw.app.channels")
    base = types.ModuleType("qwenpaw.app.channels.base")
    schemas = types.ModuleType("qwenpaw.schemas")
    base.BaseChannel = BaseChannel
    schemas.ContentType = ContentType
    schemas.TextContent = TextContent
    qwenpaw.app = app
    app.channels = channels
    channels.base = base
    qwenpaw.schemas = schemas

    sys.modules["qwenpaw"] = qwenpaw
    sys.modules["qwenpaw.app"] = app
    sys.modules["qwenpaw.app.channels"] = channels
    sys.modules["qwenpaw.app.channels.base"] = base
    sys.modules["qwenpaw.schemas"] = schemas

    _install_approval_stubs(qwenpaw, app)
    _install_tool_registry_stubs(qwenpaw)


def _install_tool_registry_stubs(qwenpaw) -> None:
    """Minimal AgentMode / ToolDescriptor, used by tools.py to reach the
    per-workspace ToolRegistry."""

    class AgentMode:
        name = ""

        def tools(self):
            return []

        def is_active(self, ctx):  # noqa: ARG002 - mirror upstream signature
            return False

    @dataclasses.dataclass(frozen=True)
    class ToolDescriptor:
        name: str
        func: object
        enabled_by_default: bool = True
        requires_modes: tuple = ()
        async_execution: bool = False
        description: str = ""

    modes = types.ModuleType("qwenpaw.modes")
    modes_base = types.ModuleType("qwenpaw.modes.base")
    modes_base.AgentMode = AgentMode

    runtime = types.ModuleType("qwenpaw.runtime")
    tool_registry = types.ModuleType("qwenpaw.runtime.tool_registry")
    tool_registry.ToolDescriptor = ToolDescriptor

    qwenpaw.modes = modes
    modes.base = modes_base
    qwenpaw.runtime = runtime
    runtime.tool_registry = tool_registry

    sys.modules["qwenpaw.modes"] = modes
    sys.modules["qwenpaw.modes.base"] = modes_base
    sys.modules["qwenpaw.runtime"] = runtime
    sys.modules["qwenpaw.runtime.tool_registry"] = tool_registry


def _install_approval_stubs(qwenpaw, app) -> None:
    """Minimal approval service, lazily imported by channel.py's approval path."""

    class ApprovalDecision(str, enum.Enum):
        APPROVED = "approved"
        DENIED = "denied"
        TIMEOUT = "timeout"

    class ApprovalScope(str, enum.Enum):
        EXACT = "exact"
        SIMILAR = "similar"

    class FakeApprovalService:
        def __init__(self):
            self.pending: dict = {}
            self.resolved: list = []

        async def get_request(self, request_id):
            return self.pending.get(request_id)

        async def resolve_request(self, request_id, decision, scope=None):
            self.resolved.append((request_id, decision, scope))
            return self.pending.pop(request_id, None)

    service = FakeApprovalService()

    approvals = types.ModuleType("qwenpaw.app.approvals")
    approvals.get_approval_service = lambda: service
    approvals.fake_service = service

    security = types.ModuleType("qwenpaw.security")
    tool_guard = types.ModuleType("qwenpaw.security.tool_guard")
    approval = types.ModuleType("qwenpaw.security.tool_guard.approval")
    approval.ApprovalDecision = ApprovalDecision
    approval.ApprovalScope = ApprovalScope

    app.approvals = approvals
    qwenpaw.security = security
    security.tool_guard = tool_guard
    tool_guard.approval = approval

    sys.modules["qwenpaw.app.approvals"] = approvals
    sys.modules["qwenpaw.security"] = security
    sys.modules["qwenpaw.security.tool_guard"] = tool_guard
    sys.modules["qwenpaw.security.tool_guard.approval"] = approval


def _install_agentscope_stubs() -> None:
    """Provide minimal agentscope.tool / agentscope.message so tools.py imports resolve."""
    if "agentscope" in sys.modules:
        return

    class TextBlock(dict):
        def __init__(self, type, text):  # noqa: A002 - mirror agentscope kwarg name
            super().__init__(type=type, text=text)
            self.type = type
            self.text = text

    class ToolResponse:
        def __init__(self, content):
            self.content = content

    agentscope = types.ModuleType("agentscope")
    message = types.ModuleType("agentscope.message")
    tool = types.ModuleType("agentscope.tool")
    message.TextBlock = TextBlock
    tool.ToolResponse = ToolResponse
    agentscope.message = message
    agentscope.tool = tool

    sys.modules["agentscope"] = agentscope
    sys.modules["agentscope.message"] = message
    sys.modules["agentscope.tool"] = tool


def _load_plugin_package():
    """Load main.py exactly like QwenPaw's PluginLoader does."""
    if MODULE_NAME in sys.modules:
        return sys.modules[MODULE_NAME]

    spec = importlib.util.spec_from_file_location(
        MODULE_NAME,
        PLUGIN_DIR / "main.py",
        submodule_search_locations=[str(PLUGIN_DIR)],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[MODULE_NAME] = module
    module.__package__ = MODULE_NAME
    module.__path__ = [str(PLUGIN_DIR)]
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def plugin_module():
    _install_qwenpaw_stubs()
    return _load_plugin_package()


@pytest.fixture(scope="session")
def channel_module(plugin_module):
    return sys.modules[f"{MODULE_NAME}.channel"]


@pytest.fixture(scope="session")
def tunnel_module(plugin_module):
    # channel.py imports tunnel_client lazily inside start(); import explicitly
    return importlib.import_module(f"{MODULE_NAME}.tunnel_client")


@pytest.fixture(scope="session")
def tools_module(plugin_module):
    _install_agentscope_stubs()
    return importlib.import_module(f"{MODULE_NAME}.tools")


class FakeTunnelClient:
    """Records outbound tunnel frames for assertions."""

    def __init__(self):
        self.chunks: list[tuple[str, str, str]] = []
        self.thinking: list[tuple[str, str, str]] = []
        self.tools: list[tuple[str, str, str, str, str]] = []
        self.tool_results: list[dict] = []
        self.done: list[tuple[str, str]] = []
        self.errors: list[tuple[str, str, str]] = []
        self.approvals: list[dict] = []
        self.closed = False

    async def send_response_chunk(self, reply_to, trace_id, content):
        self.chunks.append((reply_to, trace_id, content))

    async def send_response_thinking(self, reply_to, trace_id, content):
        self.thinking.append((reply_to, trace_id, content))

    async def send_response_tool(
        self, reply_to, trace_id, call_id, name, arguments, kind="",
    ):
        self.tools.append((reply_to, trace_id, call_id, name, arguments, kind))

    async def send_response_tool_result(
        self, reply_to, trace_id, *, call_id, ok=True, result="", error="",
        latency_ms=0, kb_hits=None,
    ):
        self.tool_results.append({
            "reply_to": reply_to,
            "trace_id": trace_id,
            "call_id": call_id,
            "ok": ok,
            "result": result,
            "error": error,
            "latency_ms": latency_ms,
            "kb_hits": kb_hits,
        })

    async def send_response_done(self, reply_to, trace_id):
        self.done.append((reply_to, trace_id))

    async def send_response_approval(self, reply_to, trace_id, payload):
        self.approvals.append({"reply_to": reply_to, "trace_id": trace_id, **payload})

    async def send_response_error(self, reply_to, trace_id, error):
        self.errors.append((reply_to, trace_id, error))

    async def close(self):
        self.closed = True


@pytest.fixture()
def fake_client():
    return FakeTunnelClient()


@pytest.fixture()
def channel(channel_module, fake_client):
    ch = channel_module.StaffOSChannel(process=None)
    ch._client = fake_client
    return ch


@pytest.fixture()
def approval_service(plugin_module):
    """Fake ApprovalService backing the stubbed qwenpaw approval modules."""
    svc = sys.modules["qwenpaw.app.approvals"].fake_service
    svc.pending.clear()
    svc.resolved.clear()
    return svc
