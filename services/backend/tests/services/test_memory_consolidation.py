"""记忆整理作业（对位 Managed Agents 的 Dreams）。

这个功能唯一的立身之本是**不改源**：整理跑完，记忆目录必须一个字没动；只有用户
显式采纳，才会新增一个记忆文件。所以这里的用例大半在钉「什么时候**没有**写入」。
"""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.core.exceptions import BadRequestError, ConflictError
from app.models.memory_consolidation import ConsolidationStatus, MemoryConsolidation
from app.schemas.memory import MemoryEntry
from app.services import memory_consolidation_service as mcs


class _FakeDb:
    """够用的假会话：作业记录不需要真库就能走完状态机。"""

    def __init__(self, active=None):
        self.added: list = []
        self.commits = 0
        self._active = active

    async def execute(self, _stmt):
        return SimpleNamespace(
            scalar_one_or_none=lambda: self._active,
            scalars=lambda: SimpleNamespace(all=lambda: []),
        )

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.commits += 1


def _job(status=ConsolidationStatus.RUNNING, instructions="") -> MemoryConsolidation:
    return MemoryConsolidation(
        instance_id="inst-1", status=status, actor="u1", instructions=instructions,
    )


async def _run(db, instance, *, instructions="") -> MemoryConsolidation:
    """跑一次整理的核心段。排队那一层单独测，见「排队」一组。"""
    return await mcs._consolidate(db, _job(instructions=instructions), instance)


def _instance():
    return SimpleNamespace(
        id="inst-1", runtime="openclaw", agent_key=None, memory_read_only=False,
    )


def _entries(n=2):
    return [
        MemoryEntry(
            path=f".openclaw/workspace/memory/2026-09-0{i + 1}/1200.md",
            title=f"记忆 {i}", content=f"内容 {i}",
            created_at=datetime(2026, 9, i + 1, tzinfo=timezone.utc),
        )
        for i in range(n)
    ]


@pytest.fixture
def wired(monkeypatch):
    """替掉外部依赖，返回一个记录了「有没有写记忆」的探针。"""
    probe = SimpleNamespace(writes=[], reads=0, prompt="")

    async def _read(_instance, _db, *, limit):
        probe.reads += 1
        probe.limit = limit
        return probe.entries

    async def _write(_instance, _db, *, path, content, actor, source, action="write"):
        probe.writes.append({"path": path, "content": content, "actor": actor})

    def _install(entries=None, output="整理后的记忆"):
        probe.entries = entries if entries is not None else _entries()

        async def _llm(_db, _system, user_content, **_kw):
            probe.prompt = user_content
            return output

        monkeypatch.setattr(mcs.memory_service, "read_memory_files", _read)
        monkeypatch.setattr(mcs.memory_service, "write_memory_path", _write)
        monkeypatch.setattr(mcs.llm_internal, "chat_completion", _llm)
        return probe

    return _install


# ── 不改源 ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_consolidation_never_touches_the_memory_files(wired):
    """整个整理过程一次写入都不能有——产出的是提案。"""
    probe = wired()
    db = _FakeDb()

    job = await _run(db, _instance())

    assert job.status == ConsolidationStatus.COMPLETED
    assert job.output == "整理后的记忆"
    assert probe.writes == []
    assert job.adopted_at is None


@pytest.mark.asyncio
async def test_adopt_adds_a_new_file_instead_of_overwriting(wired):
    """采纳是**新增**一个记忆文件，源条目原样留着。"""
    probe = wired()
    db = _FakeDb()
    instance = _instance()
    job = await _run(db, instance)

    path = await mcs.adopt(db, instance, job, actor="u1")

    assert len(probe.writes) == 1
    written = probe.writes[0]
    assert written["path"] == path
    assert "/memory/" in path and "consolidated-" in path
    # 源条目的路径没有一个出现在写入里
    assert all(e.path != written["path"] for e in probe.entries)
    assert job.adopted_path == path
    assert job.adopted_at is not None


@pytest.mark.asyncio
async def test_adopt_does_not_write_into_the_digest_dir(wired):
    """digest/summary.md 的正文从来没进过提示词，写那儿等于整理完了不生效。

    见 memory_service.build_memory_context——注入的是 read_memory_files 的条目与
    digest.interests，summary 只在状态接口里露出。
    """
    wired()
    db = _FakeDb()
    instance = _instance()
    job = await _run(db, instance)

    path = await mcs.adopt(db, instance, job, actor="u1")

    assert "/digest/" not in path


# ── 状态机 ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_no_memories_fails_instead_of_producing_an_empty_version(wired):
    """没记忆可整理时不该产出一份空的「新版」让人采纳。"""
    probe = wired(entries=[])
    db = _FakeDb()

    job = await _run(db, _instance())

    assert job.status == ConsolidationStatus.FAILED
    assert job.output is None
    assert probe.writes == []


@pytest.mark.asyncio
async def test_unavailable_model_lands_a_failed_row(wired):
    """「这次整理试过、没成」本身要能查到。"""
    wired(output=None)
    db = _FakeDb()

    job = await _run(db, _instance())

    assert job.status == ConsolidationStatus.FAILED
    assert job.error
    assert job.finished_at is not None


@pytest.mark.asyncio
async def test_a_second_job_is_refused_while_one_is_running(wired, monkeypatch):
    wired()
    monkeypatch.setattr(mcs, "run_job", _never_runs)
    db = _FakeDb(active=_job())

    with pytest.raises(ConflictError):
        await mcs.start(db, _instance(), actor="u1")


@pytest.mark.asyncio
async def test_overlong_instructions_are_refused(wired, monkeypatch):
    wired()
    monkeypatch.setattr(mcs, "run_job", _never_runs)
    db = _FakeDb()

    with pytest.raises(BadRequestError):
        await mcs.start(
            db, _instance(), actor="u1", instructions="甲" * (mcs.INSTRUCTIONS_MAX + 1),
        )


# ── 排队 ──────────────────────────────────────────────────────────

async def _never_runs(_job_id):
    raise AssertionError("排队阶段不该真的开跑")


@pytest.mark.asyncio
async def test_start_only_queues_the_job(wired, monkeypatch):
    """加了会话输入之后 prompt 大了一个量级，同步等着会把请求挂几十秒。"""
    probe = wired()
    spawned: list[str] = []

    async def _fake_run(job_id):
        spawned.append(job_id)

    monkeypatch.setattr(mcs, "run_job", _fake_run)
    db = _FakeDb()

    job = await mcs.start(db, _instance(), actor="u1")
    # 让后台 task 有机会跑一轮
    await asyncio.sleep(0)

    assert job.status == ConsolidationStatus.PENDING
    assert job.output is None
    assert probe.reads == 0          # 排队阶段不读记忆
    assert spawned == [job.id]


@pytest.mark.asyncio
async def test_queued_job_keeps_a_strong_reference(monkeypatch):
    """asyncio.create_task 的返回值不留引用会被 GC，作业就永远停在 pending。"""
    started = asyncio.Event()

    async def _fake_run(_job_id):
        started.set()
        await asyncio.sleep(0)

    monkeypatch.setattr(mcs, "run_job", _fake_run)
    db = _FakeDb()

    await mcs.start(db, _instance(), actor="u1")

    assert mcs._running, "后台 task 没有被强引用住"
    await asyncio.wait_for(started.wait(), timeout=1)


def test_instructions_limit_matches_the_official_one():
    assert mcs.INSTRUCTIONS_MAX == 4096


@pytest.mark.asyncio
async def test_unfinished_job_cannot_be_adopted(wired):
    wired()
    db = _FakeDb()
    job = MemoryConsolidation(
        instance_id="inst-1", status=ConsolidationStatus.RUNNING, actor="u1",
    )

    with pytest.raises(ConflictError):
        await mcs.adopt(db, _instance(), job, actor="u1")


@pytest.mark.asyncio
async def test_adopting_twice_is_refused(wired):
    probe = wired()
    db = _FakeDb()
    instance = _instance()
    job = await _run(db, instance)
    await mcs.adopt(db, instance, job, actor="u1")

    with pytest.raises(ConflictError):
        await mcs.adopt(db, instance, job, actor="u1")
    assert len(probe.writes) == 1


# ── 会话输入 ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_sessions_ride_along_into_the_prompt(wired, monkeypatch):
    """只看记忆会漏掉「这段时间实际发生了什么」。"""
    probe = wired()

    async def _sessions(_db, _iid, **_kw):
        return [("上周的部署", ["我: 把网关换成 8080", "员工: 已改并重启"])]

    monkeypatch.setattr(mcs, "_recent_sessions", _sessions)
    await _run(_FakeDb(), _instance())

    assert "上周的部署" in probe.prompt
    assert "把网关换成 8080" in probe.prompt


@pytest.mark.asyncio
async def test_missing_sessions_do_not_fail_the_job(wired, monkeypatch):
    """少了会话背景只是成色差一点，不该整条作业失败。"""
    wired()

    async def _sessions(_db, _iid, **_kw):
        return []

    monkeypatch.setattr(mcs, "_recent_sessions", _sessions)
    job = await _run(_FakeDb(), _instance())

    assert job.status == ConsolidationStatus.COMPLETED


def test_session_limit_stays_within_the_official_range():
    assert 1 <= mcs.SESSION_LIMIT <= 100


@pytest.mark.asyncio
async def test_cancel_only_applies_to_unfinished_jobs(wired):
    wired()
    db = _FakeDb()
    done = MemoryConsolidation(
        instance_id="inst-1", status=ConsolidationStatus.COMPLETED,
        actor="u1", output="x",
    )

    assert (await mcs.cancel(db, done)).status == ConsolidationStatus.COMPLETED
    assert (await mcs.cancel(db, MemoryConsolidation(
        instance_id="inst-1", status=ConsolidationStatus.RUNNING, actor="u1",
    ))).status == ConsolidationStatus.CANCELED


# ── 输入面 ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_source_manifest_records_what_was_read(wired):
    """采纳前要能判断「源文件在这之后有没有又被改过」，靠的就是这份清单。"""
    probe = wired()
    db = _FakeDb()

    job = await _run(db, _instance())

    assert [m["path"] for m in job.source_manifest] == [e.path for e in probe.entries]
    assert all(len(m["hash"]) == 64 for m in job.source_manifest)


@pytest.mark.asyncio
async def test_instructions_ride_along_into_the_prompt(wired):
    probe = wired()
    db = _FakeDb()

    await _run(db, _instance(), instructions="只留跟部署有关的")

    assert "只留跟部署有关的" in probe.prompt
    assert "记忆 0" in probe.prompt


@pytest.mark.asyncio
async def test_source_limit_is_passed_down(wired):
    probe = wired()
    db = _FakeDb()

    await _run(db, _instance())

    assert probe.limit == mcs.SOURCE_LIMIT


@pytest.mark.asyncio
async def test_long_entries_are_truncated_before_the_prompt(wired):
    entry = MemoryEntry(
        path="p", title="t", content="甲" * (mcs.ENTRY_EXCERPT_CHARS + 300),
    )
    probe = wired(entries=[entry])
    db = _FakeDb()

    await _run(db, _instance())

    assert "甲" * mcs.ENTRY_EXCERPT_CHARS in probe.prompt
    assert "甲" * (mcs.ENTRY_EXCERPT_CHARS + 1) not in probe.prompt
