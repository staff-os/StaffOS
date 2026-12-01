"""引擎的单点能力位（P2-E-2）。

原本这些判断是散在六处的 `runtime == "qwenpaw"` / `== "openclaw"`——一句话说的
是「只有某个引擎有这个能力」，写法却是「只有某个引擎」。接第五个引擎时得把六处
逐一读一遍，判断自己算不算。现在改成读 `RuntimeSpec` 上的声明。

这一组钉两件事：**能力位的取值没变**（谁有谁没有跟改之前一致），以及**未注册的
引擎一概按「什么都没有」处理**——接新引擎时它会先出现在实例上、后补声明，那段
时间什么都不做才是安全的。
"""

import pytest

from app.services.runtime.registries.runtime_registry import (
    RUNTIME_REGISTRY,
    RuntimeSpec,
    spec_of,
)

ENGINES = ("openclaw", "hermes", "qwenpaw", "dataagent")


def test_every_engine_is_registered():
    """下面几组断言只有在四家都注册了的前提下才有意义。"""
    assert {s.runtime_id for s in RUNTIME_REGISTRY.all_runtimes()} >= set(ENGINES)


# ── 取值没变 ──────────────────────────────────────────────────────

def test_only_qwenpaw_keeps_its_own_memory():
    """置 True 的引擎平台不做轻量抽取，也只有它产得出 digest/interests。"""
    assert [e for e in ENGINES if spec_of(e).has_native_memory] == ["qwenpaw"]


def test_only_qwenpaw_needs_its_bootstrap_suppressed():
    assert [e for e in ENGINES if spec_of(e).needs_bootstrap_suppression] == ["qwenpaw"]


def test_only_openclaw_has_canvas():
    assert [e for e in ENGINES if spec_of(e).has_canvas] == ["openclaw"]


def test_only_openclaw_takes_channel_plugins():
    """staffos 渠道插件的下发与重建都挂在这一位上。"""
    assert [e for e in ENGINES if spec_of(e).supports_channel_plugins] == ["openclaw"]


# ── 未注册的引擎 ──────────────────────────────────────────────────

@pytest.mark.parametrize("runtime", ["codex", "", None])
def test_an_unregistered_engine_has_no_capabilities(runtime):
    spec = spec_of(runtime)

    assert spec.has_native_memory is False
    assert spec.needs_bootstrap_suppression is False
    assert spec.has_canvas is False
    # 字段默认是 True（它出现时只有 openclaw 一家），兜底必须显式关掉——否则
    # 没注册的 runtime 会凭空拿到「支持渠道插件」，比原先的 == "openclaw" 更宽
    assert spec.supports_channel_plugins is False


def test_new_capability_bits_default_to_off():
    """新加的位一律默认 False：后补声明的那段时间什么都不做才是安全的。"""
    fresh = RuntimeSpec(runtime_id="whatever")

    assert fresh.has_native_memory is False
    assert fresh.needs_bootstrap_suppression is False
    assert fresh.has_canvas is False


def test_spec_of_does_not_leak_the_fallback_into_the_registry():
    """兜底是共享的只读声明，问一次不该把它注册进去。"""
    before = {s.runtime_id for s in RUNTIME_REGISTRY.all_runtimes()}

    spec_of("nope")

    assert {s.runtime_id for s in RUNTIME_REGISTRY.all_runtimes()} == before


# ── 渠道簇（P2-E-3-1）─────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", ENGINES)
async def test_channel_discovery_scans_only_where_there_are_plugins(monkeypatch, runtime):
    """有插件才需要 exec 扫目录；没有插件的引擎渠道清单是固定的。

    这条与 `_assert_openclaw_runtime`、两个接口里的「仓库自定义渠道」用的是同一
    位——四处判断说的本来就是同一件事。
    """
    from types import SimpleNamespace

    from app.services import channel_config_service as ccs

    scanned: list[str] = []

    async def _scan(instance, _db):
        scanned.append(instance.runtime)
        return []

    monkeypatch.setattr(ccs, "_discover_openclaw_channels", _scan)
    await ccs.discover_available_channels(
        SimpleNamespace(runtime=runtime, name="a1", agent_key=None), None,
    )

    assert scanned == (["openclaw"] if runtime == "openclaw" else [])


def test_repo_channel_deployment_is_refused_without_the_capability():
    """自定义渠道部署要求引擎支持渠道插件；报错的 message_key 前端在用，不能改。"""
    from types import SimpleNamespace

    import pytest as _pytest

    from app.core.exceptions import BadRequestError
    from app.services.channel_config_service import _assert_openclaw_runtime

    for engine in ENGINES:
        instance = SimpleNamespace(runtime=engine, name="a1")
        if engine == "openclaw":
            _assert_openclaw_runtime(instance)          # 不抛
            continue
        with _pytest.raises(BadRequestError) as got:
            _assert_openclaw_runtime(instance)
        assert got.value.message_key == "errors.channel.openclaw_only"


def test_a_missing_runtime_still_counts_as_openclaw():
    """runtime 为空是存量数据，这几条路一直按 openclaw 处理。"""
    from types import SimpleNamespace

    from app.services.channel_config_service import _assert_openclaw_runtime

    _assert_openclaw_runtime(SimpleNamespace(runtime=None, name="a1"))   # 不抛


@pytest.mark.asyncio
async def test_both_channel_endpoints_read_the_same_list(monkeypatch):
    """后台与门户两个渠道接口要的是同一份数据，只是入口鉴权不同。

    抄一遍就意味着以后只改一边（P2-E-3-2）。这条钉的是「两边都调同一个函数」。
    """
    from app.api import channel_configs as admin_api
    from app.api.portal import channel_configs as portal_api
    from app.services import channel_config_service as ccs

    assert admin_api.list_channels_for_api is ccs.list_channels_for_api
    assert portal_api.list_channels_for_api is ccs.list_channels_for_api


@pytest.mark.asyncio
async def test_repo_channels_are_appended_only_where_plugins_exist(monkeypatch):
    """仓库里的自定义渠道插件只对支持渠道插件的引擎有意义。"""
    from types import SimpleNamespace

    from app.services import channel_config_service as ccs

    async def _discover(_i, _db):
        return [{"id": "feishu", "order": 1}]

    monkeypatch.setattr(ccs, "discover_available_channels", _discover)
    monkeypatch.setattr(ccs, "REPO_CHANNEL_PLUGINS", {"mychan": {"dir_name": "mychan"}})

    got = {}
    for engine in ENGINES:
        listed = await ccs.list_channels_for_api(
            SimpleNamespace(runtime=engine, name="a1", agent_key=None), None,
        )
        got[engine] = [c["id"] for c in listed]

    assert got["openclaw"] == ["feishu", "mychan"]
    assert all(v == ["feishu"] for k, v in got.items() if k != "openclaw")


# ── 隧道身份剥离（P2-E-5）─────────────────────────────────────────

def _adapter(runtime):
    from app.services.runtime.config_adapter import get_config_adapter

    return get_config_adapter(runtime)


def test_qwenpaw_strips_the_source_identity_from_its_channel_entry():
    """副本一起来就用源实例的身份连隧道，会把源实例从隧道里顶掉。"""
    config = {"channels": {"staffos": {
        "enabled": True, "instance_id": "src", "token": "t",
        "api_url": "u", "tunnel_url": "v", "keep": 1,
    }}}

    _adapter("qwenpaw").strip_tunnel_identity(config)

    assert config["channels"]["staffos"] == {"enabled": True, "keep": 1}


def test_dataagent_strips_its_own_camel_case_identity_keys():
    """字段名跟 qwenpaw 不是一套——身份写在哪、叫什么，只有适配器知道。"""
    config = {"staffos": {
        "enabled": True, "instanceId": "src", "token": "t", "apiUrl": "u",
        "tunnelUrl": "v", "workspaceId": "w", "keep": 1,
    }}

    _adapter("dataagent").strip_tunnel_identity(config)

    assert config["staffos"] == {"enabled": True, "keep": 1}


@pytest.mark.parametrize("runtime", ["openclaw", "hermes"])
def test_env_only_engines_have_nothing_to_strip(runtime):
    """只走环境变量拿身份的引擎，配置文件里本来就没有可带走的东西。"""
    config = {"channels": {"staffos": {"enabled": True, "token": "t"}}}
    before = str(config)

    _adapter(runtime).strip_tunnel_identity(config)

    assert str(config) == before


@pytest.mark.parametrize("config", [{}, {"channels": None}, {"staffos": "x"}])
def test_stripping_tolerates_a_config_of_the_wrong_shape(config):
    """备份包里的配置是用户可改的自由文本，形状坏了不该把整单克隆搞挂。"""
    for engine in ENGINES:
        _adapter(engine).strip_tunnel_identity(dict(config))


@pytest.mark.asyncio
async def test_memory_capture_gates_on_the_bit_so_callers_need_not(monkeypatch):
    """extract_and_save 自己按 has_native_memory 挡住。

    tunnel/adapter 原本在调用处又判了一次 `runtime != "qwenpaw"`（P2-E-5 删掉）
    ——这条钉的是「删掉外层守卫之后行为没变」：自带记忆的引擎照样一个字都不写。
    """
    from types import SimpleNamespace

    from app.services import memory_service

    written: list[str] = []

    async def _write(_i, _db, *, path, content, actor, source, action="write"):
        written.append(path)

    monkeypatch.setattr(memory_service, "write_memory_path", _write)
    monkeypatch.setattr(memory_service, "_workspace_root", lambda _i: ".ws")

    for engine in ENGINES:
        got = await memory_service.extract_and_save(
            SimpleNamespace(runtime=engine, name="a1", agent_key=None, id="i1"),
            None, conversation_text="[我]: 把网关换成 8080", source="no_reply",
        )
        assert (got is None) is (engine == "qwenpaw")

    assert len(written) == len(ENGINES) - 1      # qwenpaw 那次一个字都没写


# ── 清空工作区会话（P2-E-5）───────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("runtime,module,fn", [
    ("openclaw", "openclaw_session", "clear_main_session"),
    ("hermes", "hermes_session", "clear_workspace_session"),
    ("qwenpaw", "qwenpaw_session", "clear_workspace_session"),
    ("dataagent", "dataagent_session", "clear_workspace_session"),
])
async def test_each_engine_clears_its_own_session_files(
    monkeypatch, runtime, module, fn,
):
    """清空工作区消息之后引擎那份会话不清，它就会「记得」已经删掉的对话。"""
    import importlib

    mod = importlib.import_module(f"app.services.{module}")
    seen: list[tuple] = []

    async def _clear(*args):
        seen.append(args)

    monkeypatch.setattr(mod, fn, _clear)
    await _adapter(runtime).clear_workspace_session("FS", "ws-1", "agent-1")

    assert len(seen) == 1
    # OpenClaw 整个容器一份主会话，不按工作区分；QwenPaw 是 per-agent 的
    assert seen[0] == {
        "openclaw": ("FS",),
        "hermes": ("FS", "ws-1"),
        "qwenpaw": ("FS", "ws-1", "agent-1"),
        "dataagent": ("FS", "ws-1"),
    }[runtime]


@pytest.mark.asyncio
async def test_an_engine_without_stored_sessions_clears_nothing():
    """默认什么都不做——没有落盘会话的引擎没有可清的东西。"""
    from app.services.runtime.config_adapter import RuntimeConfigAdapter

    class _Bare(RuntimeConfigAdapter):
        async def read_config(self, fs): ...
        async def write_config(self, fs, data): ...
        def extract_channels(self, config): ...
        def merge_channels(self, config, channels): ...
        async def restart(self, instance, db): ...
        def supported_channels(self): return []
        def translate_to_runtime(self, canonical, channel_id): return canonical
        def translate_from_runtime(self, native, channel_id): return native

    assert await _Bare().clear_workspace_session("FS", "ws-1") is None


def test_the_clear_session_sweep_covers_every_registered_engine():
    """那条查询原本硬编码四个引擎名，接第五个引擎时还得回来加一项。"""
    import inspect

    from app.api import workspaces

    src = inspect.getsource(workspaces.clear_workspace_messages)
    assert "RUNTIME_REGISTRY.all_runtimes()" in src
    assert '"openclaw", "hermes", "qwenpaw", "dataagent"' not in src


# ── 部署后补配置（P2-E-3）─────────────────────────────────────────

@pytest.mark.asyncio
async def test_openclaw_injects_all_three_pieces_after_a_deploy(monkeypatch):
    """漏掉任何一步，新起来的实例都会缺工具或缺网关配置，而且是静默地缺。

    这三行原本在部署链路里被抄了四遍（Docker、K8s 的两条分支、重建）。
    """
    from app.services import llm_config_service as svc

    done: list[str] = []

    for name in ("ensure_openclaw_gateway_config", "ensure_default_tools",
                 "ensure_staffos_channel_plugin"):
        async def _fake(_i, _db, _n=name):
            done.append(_n)
        monkeypatch.setattr(svc, name, _fake)

    await _adapter("openclaw").ensure_post_deploy_config(object(), object())

    assert done == [
        "ensure_openclaw_gateway_config",
        "ensure_default_tools",
        "ensure_staffos_channel_plugin",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", ["hermes", "qwenpaw", "dataagent"])
async def test_other_engines_have_nothing_to_inject(monkeypatch, runtime):
    from app.services import llm_config_service as svc

    async def _boom(*_a, **_kw):
        raise AssertionError("这几家没有部署后注入")

    for name in ("ensure_openclaw_gateway_config", "ensure_default_tools",
                 "ensure_staffos_channel_plugin"):
        monkeypatch.setattr(svc, name, _boom)

    await _adapter(runtime).ensure_post_deploy_config(object(), object())


@pytest.mark.parametrize("runtime,has_own,org,expected", [
    # OpenClaw 只在实例自己配了 provider 时才下发——历史行为，搬到声明上没有改它
    ("openclaw", True, [], True),
    ("openclaw", False, ["moonshot"], False),
    ("hermes", False, ["moonshot"], True),
    ("qwenpaw", False, ["moonshot"], True),
    ("dataagent", False, ["moonshot"], True),
    ("hermes", False, [], False),
    # 没注册的引擎一概不下发
    ("codex", True, ["moonshot"], False),
])
def test_org_providers_only_trigger_a_sync_where_the_spec_says_so(
    runtime, has_own, org, expected,
):
    from app.services.deploy_service import _should_sync_runtime_llm_config

    assert _should_sync_runtime_llm_config(runtime, has_own, org) is expected


def test_the_deploy_path_has_no_engine_branches_left():
    """接第五个引擎时不该再回到部署链路里加分支。"""
    import inspect

    from app.services import deploy_service

    src = inspect.getsource(deploy_service)
    for pattern in ('runtime == "', 'runtime != "', 'runtime in {', 'runtime in ('):
        assert pattern not in src, pattern
