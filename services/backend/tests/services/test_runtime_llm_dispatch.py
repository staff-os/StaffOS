"""LLM 配置的引擎分派（P2-E-1）。

`llm_config_service` 里原本散着 15 处 `runtime == "xxx"`——写配置、清遗留凭证、
同步、重启前置、待应用配置恢复，每条路各分派一次。接第五个引擎的成本就是把这些
逐一读一遍、判断要不要加一个分支。

这一组用例先把**分派的现状**钉死，再把它收进 `RuntimeConfigAdapter`。收敛前后
这个文件一字不改地通过，才叫等价重构——`llm_config_service` 的验证本来依赖真实
实例（§7.7 端到端清单，G12），把「行为不变」压到文件内容与调用去向这一层，就不用
等部署平台也能证明这次改动没动语义。
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
import yaml

from app.services import llm_config_service as svc


class FakeFS:
    """内存文件系统：写进去什么就读得出什么，删掉的记在 ``removed`` 里。"""

    def __init__(self, files: dict | None = None):
        self.files: dict[str, str] = dict(files or {})
        self.removed: list[str] = []

    async def read_text(self, path):
        return self.files.get(str(path))

    async def write_text(self, path, content, **_kw):
        self.files[str(path)] = content

    async def remove(self, path):
        self.removed.append(str(path))
        self.files.pop(str(path), None)


class _Db:
    """够用的假会话：这一组测的是分派，不是查询。"""

    def __init__(self):
        self.commits = 0

    async def execute(self, _stmt):
        return SimpleNamespace(
            scalars=lambda: SimpleNamespace(all=lambda: []),
            scalar_one_or_none=lambda: None,
        )

    def add(self, _obj):
        pass

    async def commit(self):
        self.commits += 1


def _instance(runtime: str, **kw):
    base = dict(
        id="inst-1", name="a1", runtime=runtime, compute_provider="k8s",
        cluster_id="c1", namespace="ns", proxy_token="pt", agent_key=None,
        created_by="u1", llm_config_pending=False, slug="a1",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _mount(monkeypatch, fs: FakeFS):
    @asynccontextmanager
    async def _fake(_instance, _db):
        yield fs

    monkeypatch.setattr(svc, "remote_fs", _fake)
    return fs


async def _boom(*_a, **_kw):
    raise AssertionError("不该走到这条分支")


RUNTIMES = ("openclaw", "hermes", "qwenpaw", "dataagent")


# ── 同步 ──────────────────────────────────────────────────────────

_SYNC_FNS = {
    "openclaw": "sync_openclaw_llm_config",
    "hermes": "sync_hermes_llm_config",
    "qwenpaw": "sync_qwenpaw_llm_config",
    "dataagent": "sync_dataagent_llm_config",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_sync_routes_to_its_own_engine(monkeypatch, runtime):
    seen: dict = {}

    for rt, name in _SYNC_FNS.items():
        async def _fake(_i, _db, _rt=rt, **kw):
            seen["runtime"] = _rt
            seen["kw"] = kw
        monkeypatch.setattr(svc, name, _fake)

    await svc.sync_runtime_llm_config(
        _instance(runtime), _Db(), restart_runtime_after_write=False,
    )

    assert seen["runtime"] == runtime
    # OpenClaw 的同步本就不重启，那条路不传这个开关；其余三家透传。
    assert seen["kw"] == ({} if runtime == "openclaw" else {"restart_runtime_after_write": False})


@pytest.mark.asyncio
async def test_an_unknown_runtime_is_skipped_not_raised(monkeypatch):
    """接新引擎时同步链路先跳过它，而不是把调用方炸掉。"""
    for name in _SYNC_FNS.values():
        monkeypatch.setattr(svc, name, _boom)

    await svc.sync_runtime_llm_config(_instance("codex"), _Db())


# ── 清理遗留凭证 ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_purge_openclaw_drops_only_the_providers_section(monkeypatch):
    fs = _mount(monkeypatch, FakeFS({
        ".openclaw/openclaw.json":
            '{"models": {"providers": {"p": {}}, "other": 1}, "gateway": {"a": 1}}',
    }))

    await svc.purge_inherited_llm_credentials(_instance("openclaw"), _Db())

    import json
    written = json.loads(fs.files[".openclaw/openclaw.json"])
    assert "providers" not in written["models"]
    assert written["models"]["other"] == 1
    assert written["gateway"] == {"a": 1}


@pytest.mark.asyncio
async def test_purge_hermes_clears_config_env_and_the_split_secret_file(monkeypatch):
    fs = _mount(monkeypatch, FakeFS({
        str(svc.HERMES_ENV_REL): "STAFFOS_X_API_KEY=1\nUSER_VAR=keep\n",
        ".hermes/config.yaml": yaml.safe_dump(
            {"custom_providers": [{"name": "n"}], "keep": 1}, allow_unicode=True,
        ),
    }))

    await svc.purge_inherited_llm_credentials(_instance("hermes"), _Db())

    config = yaml.safe_load(fs.files[".hermes/config.yaml"])
    assert "custom_providers" not in config and config["keep"] == 1
    env = svc._parse_dotenv(fs.files[str(svc.HERMES_ENV_REL)])
    assert env == {"USER_VAR": "keep"}
    # 拆出去那份整份都是平台写的密钥，直接删（P1-E-4）
    assert str(svc.HERMES_STAFFOS_ENV_REL) in fs.removed


@pytest.mark.asyncio
async def test_purge_qwenpaw_removes_what_the_manifest_lists(monkeypatch):
    fs = _mount(monkeypatch, FakeFS({
        svc.QWENPAW_MANAGED_MANIFEST_REL: '{"provider_ids": ["a", "b"]}',
    }))

    await svc.purge_inherited_llm_credentials(_instance("qwenpaw"), _Db())

    root = svc.QWENPAW_PROVIDERS_ROOT_REL
    assert fs.removed == [
        f"{root}/custom/a.json", f"{root}/custom/b.json",
        f"{root}/active_model.json", svc.QWENPAW_MANAGED_MANIFEST_REL,
    ]


@pytest.mark.asyncio
async def test_purge_dataagent_removes_the_intent_file(monkeypatch):
    """平台写的只有明文意图文件，删掉它就切断了 bridge 下次启动的凭证来源。"""
    fs = _mount(monkeypatch, FakeFS())

    await svc.purge_inherited_llm_credentials(_instance("dataagent"), _Db())

    assert fs.removed == [svc.DATAAGENT_PROVIDER_INTENT_REL]


@pytest.mark.asyncio
async def test_purge_on_an_unknown_runtime_touches_nothing(monkeypatch):
    fs = _mount(monkeypatch, FakeFS())

    await svc.purge_inherited_llm_credentials(_instance("codex"), _Db())

    assert fs.removed == [] and fs.files == {}


# ── 写配置 ────────────────────────────────────────────────────────

def _cfg(provider="p"):
    return SimpleNamespace(
        provider=provider, key_source="org", selected_models=[{"id": "m1"}],
        base_url=None, api_type=None, is_default=False,
    )


@pytest.fixture
def writing(monkeypatch):
    """把写配置这条路的外部依赖都换掉，只留分派与组装。"""
    monkeypatch.setattr(
        svc.instance_gateway_token, "gateway_token", lambda _i: "wp-token",
    )
    monkeypatch.setattr(
        svc, "_build_providers_config",
        lambda *_a, **_kw: {"p": {"models": [{"id": "m1"}]}},
    )
    calls: list[tuple[str, dict]] = []

    async def _hermes(_i, _db, _configs, **kw):
        calls.append(("hermes", kw))

    async def _qwenpaw(_i, _db, _configs, **kw):
        calls.append(("qwenpaw", kw))

    monkeypatch.setattr(svc, "_write_hermes_runtime_config", _hermes)
    monkeypatch.setattr(svc, "_write_qwenpaw_runtime_config", _qwenpaw)
    return calls


@pytest.mark.asyncio
async def test_writing_openclaw_lands_providers_gateway_and_default_model(
    monkeypatch, writing,
):
    fs = _mount(monkeypatch, FakeFS({".openclaw/openclaw.json": "{}"}))
    instance = _instance("openclaw")

    ok = await svc.write_instance_llm_configs(instance, _Db(), [_cfg()], "u1")

    import json
    written = json.loads(fs.files[".openclaw/openclaw.json"])
    assert ok is True
    assert written["models"]["providers"] == {"p": {"models": [{"id": "m1"}]}}
    assert written["agents"]["defaults"]["model"] == {"primary": "p/m1"}
    assert written["gateway"]["auth"]["token"] == "pt"
    assert instance.llm_config_pending is False
    assert writing == []


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", ["hermes", "qwenpaw"])
async def test_writing_delegates_and_asks_for_a_restart(monkeypatch, writing, runtime):
    _mount(monkeypatch, FakeFS())

    await svc.write_instance_llm_configs(_instance(runtime), _Db(), [_cfg()], "u1")

    assert [c[0] for c in writing] == [runtime]
    assert writing[0][1]["restart_runtime_after_write"] is True


@pytest.mark.asyncio
async def test_writing_dataagent_writes_no_file_here(monkeypatch, writing):
    """DataAgent 的凭证意图由 sync_dataagent_llm_config 单独写，这条路不碰它。"""
    fs = _mount(monkeypatch, FakeFS())

    ok = await svc.write_instance_llm_configs(_instance("dataagent"), _Db(), [_cfg()], "u1")

    assert ok is True and writing == [] and fs.files == {}


@pytest.mark.asyncio
async def test_a_pod_that_is_not_mountable_leaves_the_config_pending(monkeypatch, writing):
    @asynccontextmanager
    async def _fail(_i, _db):
        raise svc.NFSMountError("pod 不可用")
        yield  # pragma: no cover

    monkeypatch.setattr(svc, "remote_fs", _fail)
    instance = _instance("openclaw")

    ok = await svc.write_instance_llm_configs(instance, _Db(), [_cfg()], "u1")

    assert ok is False and instance.llm_config_pending is True


# ── 重启 ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_only_openclaw_syncs_plugins_before_a_restart(monkeypatch, runtime):
    """插件同步是 openclaw 专属的重启前置，别的引擎没有这一步。"""
    synced: list[str] = []

    async def _sync(_fs, instance):
        synced.append(instance.runtime)
        return []

    monkeypatch.setattr(svc, "_sync_stale_plugins", _sync)
    _mount(monkeypatch, FakeFS())

    async def _docker(_i):
        return {"status": "ok"}

    monkeypatch.setattr(svc, "_restart_runtime_docker", _docker)

    await svc.restart_runtime(_instance(runtime, compute_provider="docker"), _Db())

    assert synced == (["openclaw"] if runtime == "openclaw" else [])


_PENDING_FNS = {
    "openclaw": "_restart_with_openclaw_force_reconfig",
    "hermes": "_restart_hermes_with_pending_config",
    "qwenpaw": "_restart_qwenpaw_with_pending_config",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", list(_PENDING_FNS))
async def test_pending_config_recovery_routes_to_its_own_engine(monkeypatch, runtime):
    seen: dict = {}

    for rt, name in _PENDING_FNS.items():
        async def _fake(_i, _db, _k8s, _deploy, _rt=rt):
            seen["runtime"] = _rt
            return {"status": "ok"}
        monkeypatch.setattr(svc, name, _fake)

    async def _k8s(_i, _db):
        return object()

    monkeypatch.setattr(svc, "_get_k8s_client", _k8s)
    monkeypatch.setattr(svc, "_sync_stale_plugins", lambda *_a, **_kw: _boom())
    _mount(monkeypatch, FakeFS())

    got = await svc.restart_runtime(
        _instance(runtime, llm_config_pending=True), _Db(),
    )

    assert seen["runtime"] == runtime and got == {"status": "ok"}


@pytest.mark.asyncio
async def test_a_runtime_without_a_recovery_flow_says_so(monkeypatch):
    """没有恢复流程就明说，不能默默按普通重启走——那样 pending 的配置会丢。"""
    for name in _PENDING_FNS.values():
        monkeypatch.setattr(svc, name, _boom)

    async def _k8s(_i, _db):
        return object()

    monkeypatch.setattr(svc, "_get_k8s_client", _k8s)

    got = await svc.restart_runtime(
        _instance("dataagent", llm_config_pending=True), _Db(),
    )

    assert got["status"] == "error"


# ── 两个入口同一份实现（P2-E-1-2）────────────────────────────────

@pytest.mark.asyncio
async def test_both_openclaw_entry_points_write_the_same_file(monkeypatch, writing):
    """openclaw 原本在「保存配置」和「同步配置」里各写了一遍同样的组装。

    合并之后这两条路必须落出一模一样的文件——这正是当初两份实现会悄悄跑偏的地方
    （报错文案就已经跑偏了，一份中文一份英文）。
    """
    async def _resolve(_i, _db):
        return [_cfg()], {}

    monkeypatch.setattr(svc, "_resolve_effective_llm_configs", _resolve)

    saved = _mount(monkeypatch, FakeFS({".openclaw/openclaw.json": "{}"}))
    await svc.write_instance_llm_configs(_instance("openclaw"), _Db(), [_cfg()], "u1")

    synced = _mount(monkeypatch, FakeFS({".openclaw/openclaw.json": "{}"}))
    await svc.sync_openclaw_llm_config(_instance("openclaw"), _Db())

    assert saved.files == synced.files


@pytest.mark.asyncio
async def test_an_unparsable_config_is_never_overwritten(monkeypatch, writing):
    """读不懂就不写：覆盖掉一份看不懂的 openclaw.json 等于删了用户的配置。"""
    fs = _mount(monkeypatch, FakeFS({".openclaw/openclaw.json": "{ 这不是 JSON"}))

    with pytest.raises(svc.AppException) as got:
        await svc.write_instance_llm_configs(_instance("openclaw"), _Db(), [_cfg()], "u1")

    assert "无法解析" in str(got.value.message)
    assert fs.files[".openclaw/openclaw.json"] == "{ 这不是 JSON"
