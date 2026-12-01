"""记忆服务单元测试 — front matter 解析、记忆文件读写、上下文构建。"""

from unittest.mock import MagicMock, patch

import pytest

from app.services.memory_service import (
    _parse_front_matter,
    build_memory_context,
    extract_and_save,
    read_digest,
    read_memory_files,
    write_memory,
)


class FakeFS:
    """支持 read_text / write_text / list_dir 的最小 RemoteFS 替身。"""

    def __init__(self, files: dict[str, str] | None = None):
        self.files = dict(files or {})
        self.written: dict[str, str] = {}

    async def read_text(self, path: str):
        return self.files.get(path)

    async def write_text(self, path: str, content: str) -> None:
        self.files[path] = content
        self.written[path] = content

    async def list_dir(self, path: str):
        """返回 path 下直接子项的列表，每项为 {name, is_dir, modified_at}。"""
        if not path.endswith("/"):
            path += "/"
        children: list[dict] = {}
        for fpath in self.files:
            if fpath.startswith(path):
                rest = fpath[len(path):]
                parts = rest.split("/", 1)
                name = parts[0]
                if name not in children:
                    is_dir = len(parts) > 1
                    children[name] = {
                        "name": name,
                        "is_dir": is_dir,
                        "modified_at": 1700000000 if not is_dir else 0,
                    }
        return list(children.values())


def _make_instance(runtime="openclaw", agent_key=None, instance_id="inst-1"):
    """创建一个最小 Instance mock。"""
    inst = MagicMock()
    inst.id = instance_id
    inst.runtime = runtime
    inst.agent_key = agent_key
    inst.created_by = "user-1"
    inst.name = "Test Agent"
    # 必须显式给假：MagicMock 的未定义属性是个真值，只读闸会把每次写入都拦下来。
    # 这个字段一旦门禁化，mock 就得跟着真模型的默认值走。
    inst.memory_read_only = False
    return inst


def _patch_remote_fs(fs: FakeFS):
    """返回一个 patch，将 remote_fs 替换为返回 FakeFS 的 async context manager。"""

    class _CM:
        async def __aenter__(self):
            return fs

        async def __aexit__(self, *args):
            pass

    return patch(
        "app.services.memory_service.remote_fs",
        return_value=_CM(),
    )


# ── _parse_front_matter ───────────────────────────


def test_parse_front_matter_extracts_title_and_body():
    raw = "---\ntitle: My Memory\ncreated_at: 2026-08-12\n---\n\nBody text here."
    title, body = _parse_front_matter(raw)
    assert title == "My Memory"
    assert body == "Body text here."


def test_parse_front_matter_no_front_matter():
    raw = "Just plain text without front matter."
    title, body = _parse_front_matter(raw)
    assert title == ""
    assert body == "Just plain text without front matter."


def test_parse_front_matter_with_quoted_title():
    raw = '---\ntitle: "Quoted Title"\n---\n\nContent'
    title, body = _parse_front_matter(raw)
    assert title == "Quoted Title"
    assert body == "Content"


def test_parse_front_matter_empty_body():
    raw = "---\ntitle: Empty\n---\n"
    title, body = _parse_front_matter(raw)
    assert title == "Empty"
    assert body == ""


# ── read_memory_files ─────────────────────────────


@pytest.mark.asyncio
async def test_read_memory_files_returns_entries():
    fs = FakeFS({
        ".openclaw/memory/2026-08-12/100000.md": "---\ntitle: User Preferences\n---\n\nLikes short replies.",
        ".openclaw/memory/2026-08-11/200000.md": "---\ntitle: Project Info\n---\n\nProject deadline: Aug 20.",
    })
    inst = _make_instance()
    db = MagicMock()

    with _patch_remote_fs(fs):
        entries = await read_memory_files(inst, db, limit=10)

    assert len(entries) == 2
    # Newest first (sorted by date dir descending)
    assert entries[0].title == "User Preferences"
    assert entries[0].content == "Likes short replies."
    assert entries[1].title == "Project Info"
    # created_at parsed from directory name
    assert entries[0].created_at is not None
    assert entries[0].created_at.year == 2026
    assert entries[0].created_at.month == 8
    assert entries[0].created_at.day == 12


@pytest.mark.asyncio
async def test_read_memory_files_empty_when_no_directory():
    fs = FakeFS({})
    inst = _make_instance()
    db = MagicMock()

    with _patch_remote_fs(fs):
        entries = await read_memory_files(inst, db)

    assert entries == []


@pytest.mark.asyncio
async def test_read_memory_files_respects_limit():
    files = {}
    for day in range(1, 6):
        files[f".openclaw/memory/2026-08-{day:02d}/000001.md"] = f"---\ntitle: Day {day}\n---\n\nContent {day}"
    fs = FakeFS(files)
    inst = _make_instance()
    db = MagicMock()

    with _patch_remote_fs(fs):
        entries = await read_memory_files(inst, db, limit=3)

    assert len(entries) == 3


@pytest.mark.asyncio
async def test_read_memory_files_skips_non_md_files():
    fs = FakeFS({
        ".openclaw/memory/2026-08-12/100000.md": "---\ntitle: Memory\n---\n\nContent",
        ".openclaw/memory/2026-08-12/data.json": '{"key": "value"}',
    })
    inst = _make_instance()
    db = MagicMock()

    with _patch_remote_fs(fs):
        entries = await read_memory_files(inst, db)

    assert len(entries) == 1
    assert entries[0].title == "Memory"


# ── read_digest ───────────────────────────────────


@pytest.mark.asyncio
async def test_read_digest_returns_none_for_non_qwenpaw():
    inst = _make_instance(runtime="openclaw")
    db = MagicMock()
    with _patch_remote_fs(FakeFS()):
        result = await read_digest(inst, db)
    assert result is None


@pytest.mark.asyncio
async def test_read_digest_reads_interests_and_summary():
    fs = FakeFS({
        ".qwenpaw/workspaces/default/digest/interests.yaml": "- 项目管理\n- 数据分析\n- 会议效率\n",
        ".qwenpaw/workspaces/default/digest/summary.md": "Consolidated summary text.",
    })
    inst = _make_instance(runtime="qwenpaw", agent_key="default")
    db = MagicMock()

    with _patch_remote_fs(fs):
        digest = await read_digest(inst, db)

    assert digest is not None
    assert "项目管理" in digest.interests
    assert "数据分析" in digest.interests
    assert digest.summary == "Consolidated summary text."


# ── write_memory ──────────────────────────────────


@pytest.mark.asyncio
async def test_write_memory_creates_file_with_front_matter():
    fs = FakeFS({})
    inst = _make_instance()
    db = MagicMock()

    with _patch_remote_fs(fs):
        path = await write_memory(inst, db, content="Test memory content", title="Test Title")

    assert path is not None
    assert "memory/" in path
    assert path.endswith(".md")
    # File was written
    assert path in fs.written
    content = fs.written[path]
    assert "title: Test Title" in content
    assert "Test memory content" in content


# ── build_memory_context ──────────────────────────


@pytest.mark.asyncio
async def test_build_memory_context_empty_when_no_memories():
    fs = FakeFS({})
    inst = _make_instance()
    db = MagicMock()

    with _patch_remote_fs(fs):
        ctx = await build_memory_context(inst, db)

    assert ctx == ""


@pytest.mark.asyncio
async def test_build_memory_context_formats_entries():
    fs = FakeFS({
        ".openclaw/memory/2026-08-12/100000.md": "---\ntitle: Preferences\n---\n\nUser likes concise answers.",
    })
    inst = _make_instance()
    db = MagicMock()

    with _patch_remote_fs(fs):
        ctx = await build_memory_context(inst, db)

    assert ctx != ""
    assert "Preferences" in ctx
    assert "User likes concise answers." in ctx
    assert "2026-08-12" in ctx


@pytest.mark.asyncio
async def test_build_memory_context_truncates_at_max_chars():
    long_content = "A" * 5000
    fs = FakeFS({
        ".openclaw/memory/2026-08-12/100000.md": f"---\ntitle: Long\n---\n\n{long_content}",
    })
    inst = _make_instance()
    db = MagicMock()

    with _patch_remote_fs(fs):
        ctx = await build_memory_context(inst, db, max_chars=200)

    assert len(ctx) <= 300  # Allow some overhead for formatting


# ── extract_and_save ──────────────────────────────


@pytest.mark.asyncio
async def test_extract_and_save_returns_none_for_qwenpaw():
    inst = _make_instance(runtime="qwenpaw")
    db = MagicMock()
    result = await extract_and_save(inst, db, conversation_text="Some conversation")
    assert result is None


@pytest.mark.asyncio
async def test_extract_and_save_returns_none_for_empty_text():
    inst = _make_instance()
    db = MagicMock()
    result = await extract_and_save(inst, db, conversation_text="")
    assert result is None


@pytest.mark.asyncio
async def test_extract_and_save_writes_memory_file():
    fs = FakeFS({})
    inst = _make_instance(runtime="openclaw")
    db = MagicMock()

    with _patch_remote_fs(fs):
        path = await extract_and_save(
            inst, db, conversation_text="User mentioned deadline is August 20.",
        )

    assert path is not None
    assert "memory/" in path
    assert path in fs.written
    content = fs.written[path]
    assert "User mentioned deadline is August 20." in content
    assert "title: 对话记忆" in content
