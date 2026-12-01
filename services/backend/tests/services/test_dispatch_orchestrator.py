"""调度编排的委派环节。

这里钉的是「用户看到什么」与「run 树长成什么样」：一次委派必须在父流上成对出现
``tool.invoked`` / ``tool.completed``，被委派者的细节必须落到子 run 名下而不是混进
父流，单人与多人的正文走向必须不同（单人直传、多人收进工具结果等汇总）。

不连 DB —— 用假会话接住 emitter 的落库，用假隧道接住委派。
"""

from types import SimpleNamespace

from app.models.agent_run import AgentRun
from app.models.agent_run_event import AgentRunEvent
from app.schemas.triage import TriagePlan
from app.services import delegation
from app.services.agent_event_emitter import AgentEventEmitter
from app.services.delegation import DelegationStatus
from app.services.dispatch import orchestrator
from app.services.triage import matcher
from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType

# 不加 pytestmark.asyncio —— 仓库配了 asyncio_mode=auto，加了反而让本文件里的
# 同步用例报「marked with asyncio but not async」。

_INSTANCE = "inst-1"


class FakeSession:
    """够 AgentEventEmitter 用的假 AsyncSession：只记下写了什么。"""

    def __init__(self, instance=None):
        self.runs: list[AgentRun] = []
        self.events: list[AgentRunEvent] = []
        self.commits = 0
        self.instance = instance

    def add(self, obj):
        if isinstance(obj, AgentRun):
            self.runs.append(obj)
        elif isinstance(obj, AgentRunEvent):
            self.events.append(obj)

    async def commit(self):
        self.commits += 1

    async def execute(self, *_args, **_kwargs):
        return None

    async def scalar(self, *_args, **_kwargs):
        """标量查询恒为空：会话查不到项目，委派跳过项目作用域二次校验。"""
        return None

    async def get(self, _model, _pk):
        """``db.get(Instance, ...)``：产物识别要按实例算 workspace 根。"""
        return self.instance


class FakeStream:
    def __init__(self, messages):
        self._messages = list(messages)
        self._i = 0

    request_id = "req-1"

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._i >= len(self._messages):
            raise StopAsyncIteration
        mtype, payload = self._messages[self._i]
        self._i += 1
        return TunnelMessage(type=mtype, payload=payload)


class FakeAdapter:
    def __init__(self, messages, *, connected: bool = True):
        self._messages = messages
        self._connected = connected

    async def wait_until_connected(self, instance_id, *, timeout=12.0):
        return self._connected

    async def send_chat_request(self, instance_id, messages, **kwargs):
        return FakeStream(self._messages)

    async def send_chat_cancel(self, instance_id, request_id):
        return True


def _run():
    # workspace_id=None：单聊模式（没建临时群），群聊那一路的副作用全部跳过
    return SimpleNamespace(
        id="disp-1", session_id="sess-1", user_id="user-1", workspace_id=None,
    )


def _candidate(name="小财"):
    return orchestrator.matcher.Candidate(
        instance_id=_INSTANCE, name=name, description="财务分析",
        summary="", keywords=[], cluster_id="c1", online=True,
    )


def _emitter(db):
    return AgentEventEmitter(
        db=db, session_id="sess-1", user_id="user-1", instance_id=None,
        model=orchestrator.DISPATCHER_MODEL, goal="目标", dispatch_run_id="disp-1",
    )


async def _collect(gen):
    return [item async for item in gen]


def _types(events: list[AgentRunEvent], run_id: str) -> list[str]:
    return [e.type for e in events if e.run_id == run_id]


async def _delegate(
    monkeypatch, messages, *, solo: bool, candidate=None, instance=None,
    as_self: bool = False,
):
    monkeypatch.setattr(delegation, "tunnel_adapter", FakeAdapter(messages))
    db = FakeSession(instance=instance)
    emitter = _emitter(db)
    await emitter.start()
    actions: list[dict] = []
    budget = {"input_tokens": 0, "output_tokens": 0, "delegations": 0}

    sse = await _collect(orchestrator._delegate_one(
        db, run=_run(), emitter=emitter, index=0, instance_id=_INSTANCE,
        candidate=candidate if candidate is not None else _candidate(),
        objective="算一下上季度毛利", solo=solo, idle_timeout_s=5.0,
        cancel_event=None, actions=actions, budget=budget, as_self=as_self,
    ))
    return db, emitter, sse, actions, budget


def _chunk(text):
    return (TunnelMessageType.CHAT_RESPONSE_CHUNK, {"content": text})


def _done(**usage):
    return (TunnelMessageType.CHAT_RESPONSE_DONE, {"usage": usage} if usage else {})


# ── run 树 ─────────────────────────────────────────────

async def test_delegation_creates_child_run_under_parent(monkeypatch):
    db, emitter, _, actions, _ = await _delegate(
        monkeypatch, [_chunk("毛利 32%"), _done()], solo=True,
    )

    parent = next(r for r in db.runs if r.id == emitter.run_id)
    child = next(r for r in db.runs if r.id != emitter.run_id)

    assert parent.parent_run_id is None
    assert parent.dispatch_run_id == "disp-1"
    assert parent.instance_id is None

    assert child.parent_run_id == emitter.run_id
    assert child.dispatch_run_id == "disp-1"
    assert child.instance_id == _INSTANCE


async def test_child_run_id_reported_in_action(monkeypatch):
    db, emitter, _, actions, _ = await _delegate(
        monkeypatch, [_chunk("好"), _done()], solo=True,
    )
    child = next(r for r in db.runs if r.id != emitter.run_id)
    assert actions[0]["child_run_id"] == child.id


async def test_parent_stream_pairs_tool_invoked_and_completed(monkeypatch):
    _, emitter, sse, _, _ = await _delegate(
        monkeypatch, [_chunk("结论"), _done()], solo=True,
    )
    blob = "".join(sse)
    assert blob.count('"type":"tool.invoked"') == 1
    assert blob.count('"type":"tool.completed"') == 1
    assert orchestrator.DELEGATE_TOOL in blob
    # 换人标记必须先于工具调用发出，否则前端无法归属后面的正文
    assert blob.index('"agent.handoff"') < blob.index('"tool.invoked"')


# ── 单人 vs 多人的正文走向 ────────────────────────────

async def test_solo_forwards_text_to_parent_stream(monkeypatch):
    db, emitter, sse, actions, _ = await _delegate(
        monkeypatch, [_chunk("毛利 32%"), _done()], solo=True,
    )

    assert "message.delta" in _types(db.events, emitter.run_id)
    # 单人时不再把正文塞一份进工具结果
    assert '"text":""' in "".join(sse)
    # 但 actions 里要留全文，汇总和落库都靠它
    assert actions[0]["text"] == "毛利 32%"


async def test_multi_keeps_text_out_of_parent_stream(monkeypatch):
    db, emitter, sse, actions, _ = await _delegate(
        monkeypatch, [_chunk("毛利 32%"), _done()], solo=False,
    )

    assert "message.delta" not in _types(db.events, emitter.run_id)
    assert "毛利 32%" in "".join(sse)  # 收在 tool.completed 的 result 里
    assert actions[0]["text"] == "毛利 32%"


async def test_child_always_records_text_regardless_of_solo(monkeypatch):
    for solo in (True, False):
        db, emitter, _, _, _ = await _delegate(
            monkeypatch, [_chunk("答"), _done()], solo=solo,
        )
        child = next(r for r in db.runs if r.id != emitter.run_id)
        assert "message.delta" in _types(db.events, child.id), solo


# ── 中间态归属 ─────────────────────────────────────────

async def test_child_tool_events_stay_on_child_run(monkeypatch):
    db, emitter, sse, _, _ = await _delegate(monkeypatch, [
        (TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT,
         {"stream": "tool", "data": {"toolCallId": "c1", "phase": "start",
                                     "name": "read_file", "args": {"path": "a"}}}),
        (TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT,
         {"stream": "tool", "data": {"toolCallId": "c1", "phase": "result",
                                     "result": "ok"}}),
        _chunk("答"), _done(),
    ], solo=True)

    child = next(r for r in db.runs if r.id != emitter.run_id)
    child_types = _types(db.events, child.id)
    assert "tool.invoked" in child_types
    assert "tool.completed" in child_types

    # 父流只有一对（那次委派自己的），子 run 的工具不上父流
    blob = "".join(sse)
    assert blob.count('"type":"tool.invoked"') == 1
    # 但要有进度让用户看到对方在干活
    assert '"type":"tool.progress"' in blob
    assert "read_file" in blob


# ── 通用助手自己干活（as_self） ────────────────────────
#
# 同一条执行链路，只有呈现不同：父流本来就是通用助手的流，再套一层「委派给通用
# 助手」的外壳等于让它自己转交给自己。子 run 照旧完整落库，下钻回放不受影响。

async def test_self_run_drops_the_delegation_wrapper(monkeypatch):
    _, _, sse, actions, _ = await _delegate(
        monkeypatch, [_chunk("利息 96 万"), _done()], solo=True, as_self=True,
    )
    blob = "".join(sse)

    assert "agent.handoff" not in blob
    assert orchestrator.DELEGATE_TOOL not in blob
    # 正文照样直传父流，落库的 action 也照旧
    assert "利息 96 万" in blob
    assert actions[0]["text"] == "利息 96 万"


async def test_self_run_puts_its_own_tools_on_the_parent_stream(monkeypatch):
    """工具卡要摆到父流上 —— 否则单聊里只剩一段正文，看不到它到底查了什么。"""
    db, emitter, sse, _, _ = await _delegate(monkeypatch, [
        (TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT,
         {"stream": "tool", "data": {"toolCallId": "c1", "phase": "start",
                                     "name": "web_search", "args": {"q": "利率"}}}),
        (TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT,
         {"stream": "tool", "data": {"toolCallId": "c1", "phase": "result",
                                     "result": "ok"}}),
        _chunk("答"), _done(),
    ], solo=True, as_self=True)

    blob = "".join(sse)
    assert "web_search" in blob
    # 只有它自己那一对：委派外壳没了，进度条也不需要了
    assert blob.count('"type":"tool.invoked"') == 1
    assert blob.count('"type":"tool.completed"') == 1
    assert '"type":"tool.progress"' not in blob

    # 子 run 仍然完整落库
    child = next(r for r in db.runs if r.id != emitter.run_id)
    assert "tool.invoked" in _types(db.events, child.id)


async def test_child_plan_recorded_on_child_run(monkeypatch):
    db, emitter, _, _, _ = await _delegate(monkeypatch, [
        (TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT,
         {"stream": "plan", "data": {"steps": ["拉数据", {"title": "算毛利"}, {}]}}),
        _chunk("答"), _done(),
    ], solo=True)

    child = next(r for r in db.runs if r.id != emitter.run_id)
    plan = next(e for e in db.events if e.run_id == child.id and e.type == "plan.created")
    assert [s["title"] for s in plan.payload["steps"]] == ["拉数据", "算毛利"]


# ── 失败语义 ───────────────────────────────────────────

async def test_offline_delegation_marks_child_run_failed(monkeypatch):
    monkeypatch.setattr(
        delegation, "tunnel_adapter", FakeAdapter([], connected=False),
    )
    db = FakeSession()
    emitter = _emitter(db)
    await emitter.start()
    actions: list[dict] = []
    budget = {"input_tokens": 0, "output_tokens": 0, "delegations": 0}

    sse = await _collect(orchestrator._delegate_one(
        db, run=_run(), emitter=emitter, index=0, instance_id=_INSTANCE,
        candidate=_candidate(), objective="做事", solo=True, idle_timeout_s=0.05,
        cancel_event=None, actions=actions, budget=budget,
    ))

    assert actions[0]["status"] == DelegationStatus.offline.value
    child = next(r for r in db.runs if r.id != emitter.run_id)
    assert "run.error" in _types(db.events, child.id)
    blob = "".join(sse)
    assert '"ok":false' in blob
    assert budget["delegations"] == 1


async def test_usage_accumulates_into_budget(monkeypatch):
    _, _, _, _, budget = await _delegate(
        monkeypatch, [_chunk("答"), _done(input_tokens=100, output_tokens=20)],
        solo=True,
    )
    assert budget == {"input_tokens": 100, "output_tokens": 20, "delegations": 1}


# ── 上下文提示 ─────────────────────────────────────────

async def test_multi_delegation_passes_role_hint(monkeypatch):
    captured: dict = {}

    class _Adapter(FakeAdapter):
        async def send_chat_request(self, instance_id, messages, **kwargs):
            captured["messages"] = messages
            captured["session_key"] = kwargs.get("session_key")
            return FakeStream([_chunk("答"), _done()])

    monkeypatch.setattr(delegation, "tunnel_adapter", _Adapter([]))
    db = FakeSession()
    emitter = _emitter(db)
    await emitter.start()
    await _collect(orchestrator._delegate_one(
        db, run=_run(), emitter=emitter, index=0, instance_id=_INSTANCE,
        candidate=_candidate(), objective="算毛利", solo=False, idle_timeout_s=5.0,
        cancel_event=None, actions=[], budget={
            "input_tokens": 0, "output_tokens": 0, "delegations": 0,
        },
    ))

    content = captured["messages"][0]["content"]
    assert "财务分析" in content
    assert "算毛利" in content
    # key 按会话而不是按 run —— 同一条会话的第二轮分派要接着上一轮的记忆跑
    assert captured["session_key"] == "dispatch-sess-1"


async def test_solo_delegation_adds_session_dir_but_no_role_hint(monkeypatch):
    captured: dict = {}

    class _Adapter(FakeAdapter):
        async def send_chat_request(self, instance_id, messages, **kwargs):
            captured["messages"] = messages
            return FakeStream([_chunk("答"), _done()])

    monkeypatch.setattr(delegation, "tunnel_adapter", _Adapter([]))
    db = FakeSession()
    emitter = _emitter(db)
    await emitter.start()
    await _collect(orchestrator._delegate_one(
        db, run=_run(), emitter=emitter, index=0, instance_id=_INSTANCE,
        candidate=_candidate(), objective="算毛利", solo=True, idle_timeout_s=5.0,
        cancel_event=None, actions=[], budget={
            "input_tokens": 0, "output_tokens": 0, "delegations": 0,
        },
    ))

    content = captured["messages"][0]["content"]
    # 单人时不加协作/定位提示，目标原样收尾
    assert content.endswith("算毛利")
    assert "财务分析" not in content
    # 但会话专属目录必须告知：产物识别扫的就是这个目录，agent 不写进来就找不到
    assert "/sess-1/" in content


async def test_delegation_in_a_group_carries_the_group_context(monkeypatch):
    """建了群就把群上下文一起带上 —— 与用户在群里 @ 他时是同一份口径。

    此前首轮只给一句 objective，员工要等到用户追问才第一次看见群的全貌，
    「首轮做的」和「追问后做的」像出自两个人。
    """
    captured: dict = {}
    asked: list[dict] = []

    class _Adapter(FakeAdapter):
        async def send_chat_request(self, instance_id, messages, **kwargs):
            captured["messages"] = messages
            return FakeStream([_chunk("答"), _done()])

    async def _fake_ctx(_db, **kw):
        asked.append(kw)
        return "【群：季度复盘】\n最近消息：\n[10:00 张三]: 我想推进这件事"

    monkeypatch.setattr(delegation, "tunnel_adapter", _Adapter([]))
    monkeypatch.setattr(orchestrator, "_group_context_prompt", _fake_ctx)
    monkeypatch.setattr(orchestrator, "_invite_member", _async_return(None))
    monkeypatch.setattr(orchestrator, "_dispatcher_say", _async_return(None))

    run = _run()
    run.workspace_id = "ws-1"
    db = FakeSession()
    emitter = _emitter(db)
    await emitter.start()
    await _collect(orchestrator._delegate_one(
        db, run=run, emitter=emitter, index=0, instance_id=_INSTANCE,
        candidate=_candidate(), objective="算毛利", solo=True, idle_timeout_s=5.0,
        cancel_event=None, actions=[], budget={
            "input_tokens": 0, "output_tokens": 0, "delegations": 0,
        },
    ))

    content = captured["messages"][0]["content"]
    assert content.startswith("【群：季度复盘】")
    # 群上下文要在人已入群、分派已落库之后取，员工才能在成员表里看见自己
    assert asked[0]["workspace_id"] == "ws-1"
    assert asked[0]["instance_id"] == _INSTANCE
    # 产物目录换成群目录：用户后续在群里 @ 走的常规链路只认 group/{ws_id}/
    assert "/group/ws-1" in content


# ── 产物登记 ───────────────────────────────────────────

_FAKE_INSTANCE = SimpleNamespace(id=_INSTANCE, runtime="qwenpaw", agent_key=None)
_WS_REL = ".qwenpaw/workspaces/default/workspace"


def _fake_snapshot(monkeypatch, *snapshots):
    """按调用顺序返回**约定目录**的快照（第一次是委派前，第二次是委派后）。

    workspace 根的兜底扫描（带 ``max_depth``）另算一条队列，恒返回空：这些用例钉
    的是约定目录那条路，让根扫描也吃同一份队列会把「委派前 / 委派后」错开一位。
    """
    queue = list(snapshots)

    async def _snapshot(_instance, _db, _root, max_depth=None, skip_dir=None):
        if max_depth is not None:
            return {}
        return queue.pop(0) if queue else {}

    monkeypatch.setattr(orchestrator, "snapshot_sandbox_files", _snapshot)


def _fake_probe(monkeypatch, status: str, size: int | None):
    async def _probe(_instance, _db, _rel_path):
        return status, size

    monkeypatch.setattr(orchestrator, "probe_sandbox_file", _probe)


def _send_file(path: str, result: str = "Sent report.pdf"):
    return [
        (TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT,
         {"stream": "tool", "data": {
             "toolCallId": "c1", "phase": "start",
             "name": "send_file_to_user", "args": {"file_path": path}}}),
        (TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT,
         {"stream": "tool", "data": {
             "toolCallId": "c1", "phase": "result", "result": result}}),
    ]


def _artifacts(events: list[AgentRunEvent], run_id: str) -> list[dict]:
    return [
        e.payload["artifact"] for e in events
        if e.run_id == run_id and e.type == "artifact.created"
    ]


async def test_delivered_file_becomes_parent_artifact(monkeypatch):
    """交付工具成功后立刻登记产物，下载链接才能随工具结果出现在回复里。"""
    _fake_snapshot(monkeypatch, {})
    _fake_probe(monkeypatch, "found", 2048)
    db, emitter, sse, _, _ = await _delegate(
        monkeypatch,
        [*_send_file("report.pdf"), _chunk("已生成 report.pdf"), _done()],
        solo=True, instance=_FAKE_INSTANCE,
    )

    parent = _artifacts(db.events, emitter.run_id)
    assert len(parent) == 1
    assert parent[0]["metadata"]["path"] == f"{_WS_REL}/sess-1/report.pdf"
    assert parent[0]["size"] == 2048
    # 任务会话不绑实例，产物 URL 必须自带 instance_id，下载端点才知道去哪个沙箱取
    assert f"instance_id={_INSTANCE}" in parent[0]["url"]
    # 父流要发出去，右侧产物/文件面板才有内容
    assert '"type":"artifact.created"' in "".join(sse)


async def test_delivered_file_also_recorded_on_child_run(monkeypatch):
    """子 run 也留一份，下钻回放看得到这位员工交付了什么。"""
    _fake_snapshot(monkeypatch, {})
    _fake_probe(monkeypatch, "found", 2048)
    db, emitter, _, _, _ = await _delegate(
        monkeypatch,
        [*_send_file("report.pdf"), _chunk("好"), _done()],
        solo=True, instance=_FAKE_INSTANCE,
    )

    child = next(r for r in db.runs if r.id != emitter.run_id)
    assert len(_artifacts(db.events, child.id)) == 1


async def test_missing_delivered_file_is_not_registered(monkeypatch):
    """探到文件不存在就不登记 —— 免得产物列表里挂一条死链。"""
    _fake_snapshot(monkeypatch, {})
    _fake_probe(monkeypatch, "missing", None)
    db, emitter, _, _, _ = await _delegate(
        monkeypatch,
        [*_send_file("report.pdf"), _chunk("好"), _done()],
        solo=True, instance=_FAKE_INSTANCE,
    )

    assert _artifacts(db.events, emitter.run_id) == []


async def test_failed_write_tool_registers_nothing(monkeypatch):
    """qwenpaw 工具失败不置错误位，只在输出文本里以 Error 开头，同样不能登记。"""
    _fake_snapshot(monkeypatch, {})
    _fake_probe(monkeypatch, "found", 10)
    db, emitter, _, _, _ = await _delegate(
        monkeypatch,
        [*_send_file("report.pdf", result="Error: file not found"),
         _chunk("失败了"), _done()],
        solo=True, instance=_FAKE_INSTANCE,
    )

    assert _artifacts(db.events, emitter.run_id) == []


async def test_shell_generated_file_caught_by_snapshot_diff(monkeypatch):
    """shell 里跑 python-docx 之类没有写文件工具事件，靠委派前后的快照 diff 兜住。"""
    rel = f"{_WS_REL}/sess-1/output.docx"
    _fake_snapshot(monkeypatch, {}, {rel: (100.0, 512)})
    _fake_probe(monkeypatch, "found", 512)
    db, emitter, sse, _, _ = await _delegate(
        monkeypatch, [_chunk("已生成 output.docx"), _done()],
        solo=True, instance=_FAKE_INSTANCE,
    )

    parent = _artifacts(db.events, emitter.run_id)
    assert [a["metadata"]["path"] for a in parent] == [rel]
    assert '"type":"artifact.created"' in "".join(sse)


async def test_snapshot_diff_skipped_when_delegation_failed(monkeypatch):
    """委派失败不做产物收尾 —— 半成品文件不该当交付物展示。"""
    rel = f"{_WS_REL}/sess-1/output.docx"
    _fake_snapshot(monkeypatch, {}, {rel: (100.0, 512)})
    _fake_probe(monkeypatch, "found", 512)
    monkeypatch.setattr(delegation, "tunnel_adapter", FakeAdapter([], connected=False))
    db = FakeSession(instance=_FAKE_INSTANCE)
    emitter = _emitter(db)
    await emitter.start()
    await _collect(orchestrator._delegate_one(
        db, run=_run(), emitter=emitter, index=0, instance_id=_INSTANCE,
        candidate=_candidate(), objective="算毛利", solo=True, idle_timeout_s=5.0,
        cancel_event=None, actions=[], budget={
            "input_tokens": 0, "output_tokens": 0, "delegations": 0,
        },
    ))

    assert _artifacts(db.events, emitter.run_id) == []


# ── 纯函数 ─────────────────────────────────────────────

def test_plan_steps_reflect_progress():
    steps = orchestrator._plan_steps(running="decide", done={"recall"})
    assert [(s.id, s.status.value) for s in steps] == [
        ("recall", "done"), ("decide", "running"), ("execute", "pending"),
    ]


def test_chunks_splits_long_summary_and_drops_empty():
    assert [len(c) for c in orchestrator._chunks("x" * 1100)] == [512, 512, 76]
    assert orchestrator._chunks("") == []


def test_no_delivery_message_is_actionable():
    offline = orchestrator._no_delivery_message(
        [{"status": DelegationStatus.offline.value}],
    )
    assert "不在线" in offline
    timeout = orchestrator._no_delivery_message([
        {"status": DelegationStatus.offline.value},
        {"status": DelegationStatus.timeout.value},
    ])
    assert "超时" in timeout
    empty = orchestrator._no_delivery_message(
        [{"status": DelegationStatus.empty.value}],
    )
    assert "具体" in empty


# ── 派活口径 ───────────────────────────────────────────
#
# 钉住「不该问的别问」：定得出人就直接干（不看置信度，也不跟 triage 的
# `needs_confirm` —— dispatch 只是逐个委派，不建办公室、不部署插件）；定不出人
# 也不回头让用户点选，由通用助手自己接住（`self`）。
#
# 另一条同样重要：`route_of` 只有两个取值。建群与否全看它，`single`/`group` 的
# 区别只剩「群里拉几个人」—— 改回三态就等于把「简单问题也建群」放回来了。

def _plan(decision, *, ids=("a",), confidence=0.9, needs_confirm=True, llm_used=True):
    return TriagePlan(
        decision=decision, chosen_ids=list(ids), confidence=confidence,
        reason="", llm_used=llm_used, needs_confirm=needs_confirm,
    )


def test_chosen_ids_execute_regardless_of_confidence():
    # triage 会把建群标成 needs_confirm（建群有副作用），dispatch 不跟；
    # 置信度低也照干 —— 用户保留换人的权利，但不承担选择义务。
    assert orchestrator.route_of(
        _plan("group", ids=("a", "b"), confidence=0.8, needs_confirm=True),
    ) == "delegate"
    assert orchestrator.route_of(_plan("single", confidence=0.3)) == "delegate"
    assert orchestrator.route_of(
        _plan("single", confidence=0.0, needs_confirm=False, llm_used=False),
    ) == "delegate"


def test_empty_choice_falls_back_to_self():
    """定不出人不再是「失败」—— 没人比通用助手更合适正是 self 的定义。"""
    assert orchestrator.route_of(_plan("ask", ids=(), confidence=1.0)) == "self"
    # 决策说 single 但人选被白名单过滤光了：没人可派，通用助手自己接
    assert orchestrator.route_of(_plan("single", ids=(), confidence=1.0)) == "self"


def test_self_decision_never_delegates():
    """self 是唯一不建群的分支：哪怕 LLM 顺手塞了人选也不能改道。"""
    assert orchestrator.route_of(_plan("self", ids=())) == "self"
    assert orchestrator.route_of(_plan("self", ids=("a", "b"))) == "self"


def test_delegate_stops_for_the_group_plan_but_self_never_does():
    """``needs_confirm`` 现在表示「有一张建群方案卡要摆」，只对 delegate 成立。

    这与已废除的「由谁来做」确认门不是同一件事：那张卡上是候选、必须选、不选就
    卡死；方案卡上是已经定好的方案，用户不点也会由前端倒计时自动前进。self 分支
    没有副作用可言，一律直接开跑。
    """
    delegate = orchestrator._decision_payload(
        SimpleNamespace(id="disp-1", triage_decision_id="dec-1"),
        _plan("group", ids=("a", "b"), confidence=0.8, needs_confirm=True), [],
    )
    assert delegate["route"] == "delegate"
    assert delegate["needs_confirm"] is True

    on_self = orchestrator._decision_payload(
        SimpleNamespace(id="disp-1", triage_decision_id="dec-1"),
        _plan("self", ids=(), needs_confirm=True), [],
    )
    assert on_self["route"] == "self"
    assert on_self["needs_confirm"] is False


# ── 推荐组合表格 ───────────────────────────────────────
#
# 建群之前必须先把「挑了谁、凭什么挑」讲清楚，否则视图一声不响切到群聊，用户只
# 看到一屋子不认识的人开始干活。表格由 Candidate 现成的字段渲染，不额外查询。

def _reco_cand(instance_id, name, *, description="", summary="", keywords=(), online=True):
    return matcher.Candidate(
        instance_id=instance_id, name=name, description=description,
        summary=summary, keywords=list(keywords), cluster_id="c1", online=online,
    )


def test_recommendation_renders_only_the_chosen():
    plan = _plan("group", ids=("a", "b"))
    text = orchestrator._recommendation_message(plan, [
        _reco_cand("a", "竞品调研专家", description="竞品分析", summary="竞品功能拆解"),
        _reco_cand("b", "法律顾问专家", description="法律风险", summary="合规审查"),
        _reco_cand("c", "没被选中的人", description="不该出现"),
    ])

    assert "竞品调研专家" in text and "法律顾问专家" in text
    assert "没被选中的人" not in text
    # 三列表头必须在，前端按 Markdown 表格渲染
    assert "| 专业方向 | 匹配员工 | 擅长领域 |" in text


def test_recommendation_calls_out_offline_members():
    """离线的人要点名 —— 用户等半天没动静时该知道为什么。"""
    plan = _plan("group", ids=("a", "b"))
    text = orchestrator._recommendation_message(plan, [
        _reco_cand("a", "在线的人"),
        _reco_cand("b", "离线的人", online=False),
    ])

    assert "离线的人 当前离线" in text


def test_recommendation_cell_never_breaks_the_table():
    """自述里的换行与竖线会把 Markdown 表格撑烂，必须在单元格里压掉。"""
    plan = _plan("single", ids=("a",))
    text = orchestrator._recommendation_message(plan, [
        _reco_cand("a", "数据分析师", description="取数 | 建模", summary="第一行\n第二行"),
    ])

    body = [ln for ln in text.splitlines() if ln.startswith("| 取数")]
    assert len(body) == 1
    assert body[0].count("|") == 4  # 三列 => 首尾各一根 + 中间两根


def test_recommendation_degrades_to_reason_when_nothing_matches():
    """chosen_ids 与候选对不上（权限刚被收回）时，至少还要有句理由。"""
    plan = TriagePlan(
        decision="single", chosen_ids=["gone"], confidence=0.9,
        reason="他最懂这块", llm_used=True, needs_confirm=False,
    )
    assert orchestrator._recommendation_message(plan, [_reco_cand("a", "别人")]) == "他最懂这块"


# ── 建群方案卡 ─────────────────────────────────────────
#
# 卡上是一份**已经定好的方案**（群名 / 目标 / 每人职责 / 将同步什么），不是一堆
# 等着被勾选的候选。用户不操作时前端倒计时会替他确认 —— 所以这里钉的是「方案的
# 内容对不对」，以及「建群这个副作用有没有推迟到确认之后」。

def _plan_with_name(name, *, ids=("a", "b")):
    return TriagePlan(
        decision="group", chosen_ids=list(ids), confidence=0.9, reason="",
        group_name=name, llm_used=True, needs_confirm=True,
    )


def test_group_name_prefers_the_planner_summary():
    assert orchestrator._group_name(
        _plan_with_name("竞品与法律风险"), "帮我分析一下 Dify 这个产品……",
    ) == "竞品与法律风险"


def test_group_name_falls_back_to_the_objective():
    """存量 run 与降级路径都没有 group_name，这时沿用原口径（目标前若干字）。"""
    name = orchestrator._group_name(_plan_with_name(""), "帮我分析\n一下竞品")
    assert name == "帮我分析 一下竞品"
    assert orchestrator._group_name(_plan_with_name(""), "   ") == "任务协作"


def test_member_role_prefers_the_positioning_over_the_resume():
    """卡上要的是「他来干嘛」，不是他的完整履历。"""
    assert orchestrator._member_role(
        _reco_cand("a", "甲", description="竞品分析", summary="很长的能力画像"),
    ) == "竞品分析"
    assert orchestrator._member_role(
        _reco_cand("b", "乙", summary="合规审查"),
    ) == "合规审查"
    assert orchestrator._member_role(
        _reco_cand("c", "丙", keywords=["法务", "合同"]),
    ) == "法务、合同"


async def test_group_plan_only_carries_the_chosen_in_order():
    plan = _plan_with_name("竞品与法律风险", ids=("b", "a"))
    payload = await orchestrator._group_plan_payload(
        FakeSession(), run=_dispatch_run(), plan=plan,
        candidates=[
            _reco_cand("a", "竞品调研专家", description="竞品分析"),
            _reco_cand("b", "法律顾问专家", description="法律风险"),
            _reco_cand("c", "没被选中的人", description="不该出现"),
        ],
        objective="分析竞品并评估法律风险",
    )

    assert payload["group_name"] == "竞品与法律风险"
    # 群目标就是用户的原话 —— 改写只会让用户怀疑平台听错了
    assert payload["goal"] == "分析竞品并评估法律风险"
    assert [m["name"] for m in payload["members"]] == ["法律顾问专家", "竞品调研专家"]
    assert payload["members"][0]["role"] == "法律风险"


async def test_group_plan_context_stats_degrade_to_zero():
    """数不出上下文条数不该让整张卡发不出去。"""
    payload = await orchestrator._group_plan_payload(
        FakeSession(), run=_dispatch_run(), plan=_plan_with_name("x", ids=()),
        candidates=[], objective="目标",
    )
    assert payload["context"] == {"messages": 0, "attachments": 0}
    assert payload["members"] == []


class _FakeResult:
    """``db.execute`` 的空结果 —— 编排里那几处查询在测试里一律查不到东西。"""

    def scalars(self):
        return self

    def first(self):
        return None

    def all(self):
        return []


class _FakeOrchSession(FakeSession):
    """够 ``start`` / ``resume`` 跑到底的假会话。

    真会话在 flush 时才发主键，这里在 add 的当场就补上 —— 编排拿 ``run.id`` 建
    emitter，拿不到就整棵 run 树都挂在 None 上。
    """

    def __init__(self, *, session=None):
        super().__init__()
        self.session = session
        self.seq = 0

    async def execute(self, *_args, **_kwargs):
        return _FakeResult()

    def add(self, obj):
        if getattr(obj, "id", None) is None:
            self.seq += 1
            obj.id = f"fake-{self.seq}"
        super().add(obj)

    async def flush(self):
        return None

    async def refresh(self, _obj):
        return None

    async def get(self, model, pk):
        if getattr(model, "__name__", "") == "WorkbenchSession":
            return self.session
        return super().get(model, pk)


def _dispatch_events(sse: list[str]) -> list[dict]:
    """从流里挑出 ``event: dispatch`` 的载荷。"""
    import json

    out = []
    for frame in sse:
        if not frame.startswith("event: dispatch\ndata: "):
            continue
        out.append(json.loads(frame.split("data: ", 1)[1].strip()))
    return out


def _fake_session_row():
    return SimpleNamespace(
        id="sess-1", workspace_id="ws-home", conversation_id="conv-1",
        # 预算门禁在 start() 里读这个字段；None = 无预算，直接放行不查用量。
        budget_tokens=None,
    )


def _async_return(value):
    """把一个固定值包成 async 函数，用来替掉编排里的协程依赖。"""

    async def _fn(*_a, **_kw):
        return value

    return _fn


def _enable_triage(monkeypatch):
    """打开分诊编排。

    平台默认**关闭**分诊（``dispatch_triage_enabled``）：关着时 start() 不召回、
    不跑 planner，直接把这一轮交给通用助手。所以凡是要测「召回 → 决策 → 委派」
    那条链路的用例，都得先在这里把开关打开。
    """
    monkeypatch.setattr(
        orchestrator.dispatch_settings, "triage_enabled", _async_return(True),
    )


async def test_delegate_stops_at_the_card_without_creating_anything(monkeypatch):
    """建群是有副作用的动作，必须等方案被确认 —— start() 里一个群都不许建。

    这条断言就是「简单问题不再莫名冒出一个群」的最后一道闸：谁把建群挪回
    start()，这里立刻红。
    """
    built: list = []

    async def _fake_create(_db, **kw):
        built.append(kw)
        return "ws-new"

    _enable_triage(monkeypatch)
    monkeypatch.setattr(orchestrator, "_create_group", _fake_create)
    monkeypatch.setattr(orchestrator, "_persist_turn", _async_return(None))
    monkeypatch.setattr(
        orchestrator.matcher, "recall_candidates",
        _async_return([_reco_cand("a", "竞品调研专家", description="竞品分析")]),
    )
    monkeypatch.setattr(
        orchestrator.planner, "decide",
        _async_return(_plan_with_name("竞品与法律风险", ids=("a",))),
    )
    monkeypatch.setattr(orchestrator, "_ready_assistant", _async_return(None))

    db = _FakeOrchSession()
    sse = await _collect(orchestrator.start(
        db, user=SimpleNamespace(id="user-1"), session=_fake_session_row(),
        objective="分析竞品并评估法律风险",
    ))

    assert built == []
    events = _dispatch_events(sse)
    assert [e["type"] for e in events][-1] == "confirm_required"
    card = events[-1]
    assert card["needs_confirm"] is True
    assert card["group_plan"]["group_name"] == "竞品与法律风险"
    assert [m["name"] for m in card["group_plan"]["members"]] == ["竞品调研专家"]
    # 推荐表格在建群之前就该在单聊里说完（SSE 里是转义过的 JSON，查落库的正文）
    assert any(
        "竞品调研专家" in str(e.payload)
        for e in db.events if e.type == "message.delta"
    )


async def test_card_path_closes_the_run_and_records_the_turn(monkeypatch):
    """停在方案卡上是「这一轮说完了」，不是「流断在半路」。

    两件收尾缺一不可：

    - ``run.completed`` —— 不发的话前端那条 run 一直是 running，「生成回复中…」
      转到天荒地老，用户看着就是卡死。``resume`` 用 ``run_resumed`` 在同一条 run
      上接着跑，前端据它把状态改回 running，所以这里收尾不影响后续执行。
    - ``run.summary`` —— 推荐正文得进会话历史（``_persist_turn`` 只写非空正文，
      顺带更新会话的 last_message_at）。排序键一直空着的任务会话会掉出会话列表
      第一页，对话页跟着查不到它、退化成无身份态，方案卡就没有地方摆。
    """
    turns: list[str] = []

    async def _fake_persist(_session, _run_id, content):
        turns.append(content)

    _enable_triage(monkeypatch)
    monkeypatch.setattr(orchestrator, "_persist_turn", _fake_persist)
    monkeypatch.setattr(orchestrator, "_create_group", _async_return("ws-new"))
    monkeypatch.setattr(
        orchestrator.matcher, "recall_candidates",
        _async_return([_reco_cand("a", "竞品调研专家", description="竞品分析")]),
    )
    monkeypatch.setattr(
        orchestrator.planner, "decide",
        _async_return(_plan_with_name("竞品与法律风险", ids=("a",))),
    )
    monkeypatch.setattr(orchestrator, "_ready_assistant", _async_return(None))

    db = _FakeOrchSession()
    sse = await _collect(orchestrator.start(
        db, user=SimpleNamespace(id="user-1"), session=_fake_session_row(),
        objective="分析竞品并评估法律风险",
    ))

    card_at = [
        i for i, f in enumerate(sse)
        if f.startswith("event: dispatch\ndata: ") and "confirm_required" in f
    ]
    done_at = [i for i, f in enumerate(sse) if "run.completed" in f]
    assert done_at, "停在方案卡上的这一轮没有收尾，前端会一直转「生成回复中…」"
    # 顺序也有意义：卡摆出来时进度条已经停了，而不是先摆卡再补收尾
    assert card_at and done_at[0] < card_at[0]
    assert "run.completed" in [e.type for e in db.events]
    assert turns and "竞品调研专家" in turns[0]


async def test_triage_off_goes_straight_to_the_assistant(monkeypatch):
    """分诊关着（默认）时不召回、不跑 planner，这一轮直接交给通用助手。

    钉住三件事：召回与决策一次都不该被调用（省掉的正是那层不稳定的判断）、
    执行者就是通用助手本人（``as_self``），以及不发那条三步计划 —— 前两步根本
    没跑，标成「已完成」就是在骗用户。
    """
    called: list[str] = []
    executed: list[dict] = []

    async def _fake_recall(*_a, **_kw):
        called.append("recall")
        return []

    async def _fake_decide(*_a, **_kw):
        called.append("decide")
        raise AssertionError("分诊关着时不该跑 planner")

    async def _fake_execute(_db, **kw):
        executed.append(kw)
        return
        yield  # pragma: no cover — 让它是异步生成器

    monkeypatch.setattr(orchestrator.matcher, "recall_candidates", _fake_recall)
    monkeypatch.setattr(orchestrator.planner, "decide", _fake_decide)
    monkeypatch.setattr(orchestrator, "_execute", _fake_execute)
    monkeypatch.setattr(orchestrator, "_persist_turn", _async_return(None))
    monkeypatch.setattr(orchestrator, "_drop_empty_workspace", _async_return(None))
    monkeypatch.setattr(
        orchestrator, "_ready_assistant",
        _async_return(SimpleNamespace(
            id="inst-assistant", name="通用助手",
            agent_display_name="通用助手", agent_label="统一工作入口",
            cluster_id="",
        )),
    )

    db = _FakeOrchSession()
    sse = await _collect(orchestrator.start(
        db, user=SimpleNamespace(id="user-1"), session=_fake_session_row(),
        objective="今天武汉的天气",
    ))

    assert called == []
    assert executed and executed[0]["as_self"] is True
    assert executed[0]["target_ids"] == ["inst-assistant"]
    assert executed[0]["emit_plan"] is False
    assert not any("plan.created" in f for f in sse)


async def test_group_is_created_on_confirm(monkeypatch):
    """确认之后才建群，且用的是方案里那个群名而不是目标原文。"""
    built: list[dict] = []

    async def _fake_create(_db, **kw):
        built.append(kw)
        return "ws-new"

    said: list[str] = []

    async def _fake_say(_db, _ws, content, **_kw):
        said.append(content)

    briefed: list[dict] = []

    async def _fake_brief(_db, ws, **kw):
        briefed.append({"workspace_id": ws, **kw})

    async def _fake_execute(*_a, **_kw):
        return
        yield  # pragma: no cover — 让它是异步生成器

    monkeypatch.setattr(orchestrator, "_create_group", _fake_create)
    monkeypatch.setattr(orchestrator, "_dispatcher_say", _fake_say)
    monkeypatch.setattr(orchestrator, "_seed_group_brief", _fake_brief)
    monkeypatch.setattr(orchestrator, "_execute", _fake_execute)
    monkeypatch.setattr(orchestrator, "_drop_empty_workspace", _async_return(None))
    monkeypatch.setattr(orchestrator, "_persist_turn", _async_return(None))
    monkeypatch.setattr(
        orchestrator.matcher, "recall_candidates",
        _async_return([_reco_cand("a", "竞品调研专家", description="竞品分析")]),
    )

    run = _dispatch_run()
    run.objective = "分析竞品"
    run.group_plan = {
        "group_name": "竞品与法律风险", "goal": "分析竞品",
        "members": [{"name": "竞品调研专家", "role": "竞品分析"}],
    }
    db = _FakeOrchSession(session=_fake_session_row())
    await _collect(orchestrator.resume(
        db, user=SimpleNamespace(id="user-1"), run=run, target_ids=["a"],
        note="预算两周内",
    ))

    assert len(built) == 1
    assert built[0]["name"] == "竞品与法律风险"
    assert built[0]["cluster_id"] == "c1"
    # 群里第一条交代这个群哪来的，第二条是以用户身份写的任务简报
    assert any("通用助手" in s for s in said)
    assert briefed[0]["workspace_id"] == "ws-new"
    # 补充说明既要进简报，也要留在方案里（建群成功卡还要用）
    assert briefed[0]["note"] == "预算两周内"
    assert run.group_plan["note"] == "预算两周内"


# ── 首条群消息：以用户身份发出的任务简报 ──────────────────────
#
# 平台在这里以用户的名义说了一段 LLM 生成的话，所以钉两件事：身份必须是 user
# （否则成员对它的权重、以及隧道链路取上下文的锚点都不对），内容不许冒出用户
# 没说过的约束（退化模板天然满足，LLM 那条靠 prompt 约束 + 人工回归）。

def test_brief_fallback_only_repeats_what_is_already_settled():
    text = orchestrator._brief_fallback({
        "goal": "分析竞品",
        "members": [
            {"name": "竞品调研专家", "role": "竞品分析"},
            {"name": "法律顾问专家", "role": ""},
        ],
    }, note="预算控制在两周内")

    # 以用户口吻写 —— 这条消息落库时的发送者就是用户本人
    assert "我想推进这件事：分析竞品" in text
    assert "竞品调研专家 — 竞品分析" in text
    # 没写职责的人也要出现，不能因为缺一个字段就从分工里消失
    assert "- 法律顾问专家" in text
    assert "预算控制在两周内" in text


def _capture_recorded(monkeypatch) -> list[dict]:
    """接住 ``record_message`` 的入参，并把群聊广播打掉。"""
    recorded: list[dict] = []

    async def _record(_db, **kw):
        recorded.append(kw)

    monkeypatch.setattr(
        "app.services.workspace_message_service.record_message", _record,
    )
    monkeypatch.setattr(
        "app.api.workspaces.broadcast_event", lambda *_a, **_kw: None,
    )
    return recorded


async def test_group_brief_is_sent_as_the_user(monkeypatch):
    """首条群消息的发送者必须是用户本人，附件挂在这条上。"""
    recorded = _capture_recorded(monkeypatch)
    monkeypatch.setattr(orchestrator, "_session_messages", _async_return([
        SimpleNamespace(
            content="帮我看看竞品", sender_type="user", sender_name="张三",
            attachments=[
                {"type": "file", "name": "a.pdf"},
                {"type": "citation", "name": "不该算附件"},
            ],
        ),
    ]))
    # LLM 不可用 -> 退化模板，正文里不许有用户没说过的东西
    monkeypatch.setattr(
        orchestrator.llm_internal, "chat_completion", _async_return(""),
    )

    run = _dispatch_run()
    run.objective = "分析竞品"
    await orchestrator._seed_group_brief(
        FakeSession(instance=SimpleNamespace(id="user-1", name="张三")),
        "ws-new", run=run,
        group_plan={"goal": "分析竞品", "members": [{"name": "甲", "role": "调研"}]},
    )

    assert len(recorded) == 1
    assert recorded[0]["sender_type"] == "user"
    assert recorded[0]["sender_id"] == "user-1"
    assert recorded[0]["sender_name"] == "张三"
    assert "分析竞品" in recorded[0]["content"]
    # citation 是引用来源的展示元数据，不是附件
    assert [a["name"] for a in recorded[0]["attachments"]] == ["a.pdf"]


async def test_group_brief_prefers_the_generated_draft(monkeypatch):
    """有会话历史时由 LLM 依历史写，写出来了就用它。"""
    recorded = _capture_recorded(monkeypatch)
    monkeypatch.setattr(orchestrator, "_session_messages", _async_return([
        SimpleNamespace(
            content="我们在做出海", sender_type="user", sender_name="张三",
            attachments=None,
        ),
    ]))
    monkeypatch.setattr(
        orchestrator.llm_internal, "chat_completion",
        _async_return("我们在做出海，想先摸清竞品。\n\n期望产出：\n1. 竞品清单"),
    )

    run = _dispatch_run()
    run.objective = "分析竞品"
    await orchestrator._seed_group_brief(
        FakeSession(), "ws-new", run=run, group_plan={"goal": "分析竞品"},
    )

    assert "我们在做出海" in recorded[0]["content"]
    assert recorded[0]["attachments"] is None


async def test_group_brief_without_history_skips_the_llm(monkeypatch):
    """没有会话历史就没什么可归纳的，直接用模板 —— 别为一句目标去问一次 LLM。"""
    recorded = _capture_recorded(monkeypatch)
    monkeypatch.setattr(orchestrator, "_session_messages", _async_return([]))

    called: list[int] = []

    async def _never(*_a, **_kw):
        called.append(1)
        return "不该被用上"

    monkeypatch.setattr(orchestrator.llm_internal, "chat_completion", _never)

    run = _dispatch_run()
    run.objective = "分析竞品"
    await orchestrator._seed_group_brief(
        FakeSession(), "ws-new", run=run, group_plan={"goal": "分析竞品"},
    )

    assert called == []
    assert "分析竞品" in recorded[0]["content"]


def test_member_context_puts_the_group_first():
    """群背景排在前，本轮要求排在后 —— 反过来会被一大段群历史盖掉。"""
    text = orchestrator._member_context(
        _reco_cand("a", "甲", description="竞品分析"), solo=False,
        file_dir_prompt="产物写到 group/ws-1/",
        group_context="【群：竞品与法律风险】\n最近消息……",
    )

    assert text.startswith("【群：竞品与法律风险】")
    assert text.index("多人协作") < text.index("产物写到")


def test_member_context_without_a_group_is_unchanged():
    """没建成群时一个字都不多加 —— 单聊委派的口径不能被这次改动带偏。"""
    assert orchestrator._member_context(
        None, solo=True, file_dir_prompt="产物写到 sessions/s-1/",
    ) == "产物写到 sessions/s-1/"


# ── 两个退回单聊的出口 ─────────────────────────────────
#
# 方案卡上的「先不建群，你继续帮我理一理」和群聊顶部的「退回单聊继续」是两件事：
# 前者还没建群、用户要的是助手接着说；后者群已经在了、用户只是不想再靠这群人。
# 两条都不是「取消」—— 这一组就是防着被人顺手写成 cancelled 然后什么都不产出。

async def test_declining_the_card_makes_the_assistant_do_it(monkeypatch):
    """否决方案卡不是取消任务：助手要真的接着把这一轮做完。"""
    ran: list[dict] = []

    async def _fake_self(_db, **kw):
        ran.append(kw)
        return
        yield  # pragma: no cover — 让它是异步生成器

    monkeypatch.setattr(orchestrator, "_run_self", _fake_self)
    monkeypatch.setattr(orchestrator, "_ready_assistant", _async_return("助手实例"))
    monkeypatch.setattr(orchestrator, "_persist_turn", _async_return(None))
    monkeypatch.setattr(orchestrator, "_load_top_run", _async_return(None))

    run = _dispatch_run()
    run.objective = "分析竞品"
    run.state = orchestrator.DispatchState.awaiting_confirm
    db = _FakeOrchSession(session=_fake_session_row())
    sse = await _collect(orchestrator.run_without_group(
        db, user=SimpleNamespace(id="user-1"), run=run,
    ))

    assert [e["type"] for e in _dispatch_events(sse)] == ["self_takeover"]
    assert ran[0]["assistant"] == "助手实例"
    assert ran[0]["objective"] == "分析竞品"
    # 不建群：workspace_id 一动不动，群聊那一路的副作用天然全部跳过
    assert run.workspace_id is None
    assert run.state != orchestrator.DispatchState.cancelled


async def test_handing_back_keeps_the_group(monkeypatch):
    """退回单聊时群保留不删 —— 它已经有首条消息与成员。"""
    said: list[tuple] = []

    async def _fake_say(_db, ws, content, **_kw):
        said.append((ws, content))

    monkeypatch.setattr(orchestrator, "_dispatcher_say", _fake_say)
    monkeypatch.setattr(orchestrator, "_load_top_run", _async_return(None))

    run = _dispatch_run()
    run.workspace_id = "ws-1"
    run.state = orchestrator.DispatchState.delegating
    await orchestrator.hand_back_to_chat(FakeSession(), run)

    assert run.workspace_id == "ws-1"
    assert run.state == orchestrator.DispatchState.abandoned
    # 群里得留一句交代，否则那就是一个建完就被抛下的群
    assert said[0][0] == "ws-1"
    assert "单聊" in said[0][1]
    assert "保留" in said[0][1]


async def test_handing_back_cancels_a_run_still_going(monkeypatch):
    """还在跑就先叫停，不然结果会继续灌进一个用户已经离开的群。"""
    cancelled: list[str] = []

    monkeypatch.setattr(orchestrator, "_dispatcher_say", _async_return(None))
    monkeypatch.setattr(
        orchestrator, "_load_top_run", _async_return(SimpleNamespace(id="agent-run-1")),
    )
    monkeypatch.setattr(
        orchestrator.agent_run_registry, "signal_cancel",
        lambda run_id: cancelled.append(run_id) or True,
    )

    run = _dispatch_run()
    run.workspace_id = "ws-1"
    run.state = orchestrator.DispatchState.delegating
    await orchestrator.hand_back_to_chat(FakeSession(), run)
    assert cancelled == ["agent-run-1"]

    # 已经收尾的那轮不必再叫停
    cancelled.clear()
    done = _dispatch_run()
    done.workspace_id = "ws-1"
    done.state = orchestrator.DispatchState.done
    await orchestrator.hand_back_to_chat(FakeSession(), done)
    assert cancelled == []


# ── 失败不甩锅：自动换人 → 平台执行器 → 纯文本作答 ─────
#
# 用户看到「运行失败：没有员工给出可用结果，可以重试或换人」加一张点选卡，等于
# 平台把自己该做的判断退还给他。这一组钉住三级兜底都真的接住了，且次序不乱：
# 执行器在线就该它上（它有工具，能把事做完），轮不到纯文本那一档。

class FakeMultiAdapter:
    """按实例分发不同回放的假隧道，用来编排「第一位失败、第二位成功」。"""

    def __init__(self, by_instance: dict[str, list]):
        self._by_instance = by_instance
        self.asked: list[str] = []

    async def wait_until_connected(self, instance_id, *, timeout=12.0):
        return True

    async def send_chat_request(self, instance_id, messages, **kwargs):
        self.asked.append(instance_id)
        return FakeStream(self._by_instance.get(instance_id, []))

    async def send_chat_cancel(self, instance_id, request_id):
        return True


def _cand(instance_id, name):
    return orchestrator.matcher.Candidate(
        instance_id=instance_id, name=name, description="", summary="",
        keywords=[], cluster_id="c1", online=True,
    )


def _dispatch_run():
    return SimpleNamespace(
        id="disp-1", session_id="sess-1", user_id="user-1", workspace_id=None,
        state=None, actions=[], budget_used={}, summary="", error=None,
    )


async def _execute(monkeypatch, adapter, *, targets, candidates):
    monkeypatch.setattr(delegation, "tunnel_adapter", adapter)
    db = FakeSession()
    emitter = _emitter(db)
    await emitter.start()
    run = _dispatch_run()
    sse = await _collect(orchestrator._execute(
        db, run=run, emitter=emitter, objective="算一下上季度毛利",
        target_ids=targets, candidates=candidates,
    ))
    return run, "".join(sse)


async def test_empty_response_retries_with_next_candidate(monkeypatch):
    """被派去的人交白卷时自动换人，不把「运行失败」推给用户。"""
    a, b = _cand("inst-a", "小财"), _cand("inst-b", "小账")
    adapter = FakeMultiAdapter({
        "inst-a": [_done()],                    # 一个 chunk 都没有 → empty
        "inst-b": [_chunk("毛利 32%"), _done()],
    })

    run, blob = await _execute(
        monkeypatch, adapter, targets=["inst-a"], candidates=[a, b],
    )

    assert adapter.asked == ["inst-a", "inst-b"]
    assert [x["status"] for x in run.actions] == [
        DelegationStatus.empty.value, DelegationStatus.ok.value,
    ]
    assert run.state == orchestrator.DispatchState.done
    assert run.summary == "毛利 32%"
    assert '"type": "failed"' not in blob


async def test_platform_answers_when_no_agent_delivers(monkeypatch):
    """没人交付时平台 LLM 直接作答，run 仍正常收尾。"""
    a = _cand("inst-a", "小财")

    async def _answer(*_args, **_kwargs):
        return "毛利率的算法是这样的……"

    monkeypatch.setattr(orchestrator.llm_internal, "chat_completion", _answer)

    run, blob = await _execute(
        monkeypatch, FakeMultiAdapter({"inst-a": [_done()]}),
        targets=["inst-a"], candidates=[a],
    )

    assert run.state == orchestrator.DispatchState.done
    assert run.summary == "毛利率的算法是这样的……"
    assert '"fallback": "platform_llm"' in blob
    assert '"type": "failed"' not in blob


async def test_fallback_fails_only_when_platform_llm_is_down(monkeypatch):
    """唯一保留的失败路径：平台自己也答不出来，如实让用户去配模型。"""
    a = _cand("inst-a", "小财")

    async def _unavailable(*_args, **_kwargs):
        return None

    monkeypatch.setattr(orchestrator.llm_internal, "chat_completion", _unavailable)

    run, blob = await _execute(
        monkeypatch, FakeMultiAdapter({"inst-a": [_done()]}),
        targets=["inst-a"], candidates=[a],
    )

    assert run.state == orchestrator.DispatchState.failed
    assert "errors.dispatch.no_platform_llm" in blob


def test_sse_dispatch_uses_its_own_event_name():
    """编排元信息不能挂 event: agent —— 那条流的 payload 必须是 AgentEvent。"""
    out = orchestrator.sse_dispatch({"type": "started", "objective": "中文"})
    assert out.startswith("event: dispatch\ndata: ")
    assert "中文" in out  # 不转义成 \u
    assert out.endswith("\n\n")


class _RunsResult:
    """按群查在跑的 DispatchRun。"""

    def __init__(self, runs):
        self._runs = runs

    def scalars(self):
        return SimpleNamespace(all=lambda: list(self._runs))


class _FakeCancelSession(FakeSession):
    def __init__(self, runs):
        super().__init__()
        self._runs = runs

    async def execute(self, *_args, **_kwargs):
        return _RunsResult(self._runs)


async def test_group_stop_signals_every_live_run_of_that_group(monkeypatch):
    """群聊里按停止：挂在这个群上的调度委派都要收到取消信号。

    只停隧道投递是不够的 —— 委派是挂在 DispatchRun 上跑的，漏掉它，用户按完还会
    看见结果继续往群里灌。
    """
    runs = [
        SimpleNamespace(id="disp-1", state=orchestrator.DispatchState.delegating),
        SimpleNamespace(id="disp-2", state=orchestrator.DispatchState.summarizing),
    ]
    tops = {"disp-1": SimpleNamespace(id="run-1"), "disp-2": SimpleNamespace(id="run-2")}
    signalled: list[str] = []

    async def _top(_db, dispatch_run_id):
        return tops[dispatch_run_id]

    monkeypatch.setattr(orchestrator, "_load_top_run", _top)
    monkeypatch.setattr(
        orchestrator.agent_run_registry, "signal_cancel",
        lambda rid: (signalled.append(rid), True)[1],
    )

    n = await orchestrator.cancel_group_runs(_FakeCancelSession(runs), "ws-1")

    assert n == 2
    assert signalled == ["run-1", "run-2"]


async def test_group_stop_does_not_write_the_run_state(monkeypatch):
    """状态由正在跑的那个协程自己落 —— 两个 session 抢着写同一行没有好处。"""
    run = SimpleNamespace(id="disp-1", state=orchestrator.DispatchState.delegating)

    async def _top(_db, _rid):
        return SimpleNamespace(id="run-1")

    monkeypatch.setattr(orchestrator, "_load_top_run", _top)
    monkeypatch.setattr(orchestrator.agent_run_registry, "signal_cancel", lambda _r: True)

    db = _FakeCancelSession([run])
    await orchestrator.cancel_group_runs(db, "ws-1")

    assert run.state == orchestrator.DispatchState.delegating
    assert db.commits == 0


async def test_group_stop_skips_runs_that_are_not_running_here(monkeypatch):
    """进程里没有这条 run 的取消位（早就结束、或在别的 worker 上）就不计数。"""
    run = SimpleNamespace(id="disp-1", state=orchestrator.DispatchState.delegating)

    async def _top(_db, _rid):
        return SimpleNamespace(id="run-1")

    monkeypatch.setattr(orchestrator, "_load_top_run", _top)
    monkeypatch.setattr(orchestrator.agent_run_registry, "signal_cancel", lambda _r: False)

    assert await orchestrator.cancel_group_runs(_FakeCancelSession([run]), "ws-1") == 0
