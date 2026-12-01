"""备份包里不带明文密钥 — backup_service 的排除与恢复后重下发。

平台写进实例的密钥文件（``RuntimeSpec.secret_files``）是 DB 里配置的派生物，
备份包多带一份明文只是多一个泄漏面。这里钉住三件事：排除 pattern 在两条备份
路径上语义一致、密钥文件确实被排除、恢复后会把它重新下发回去。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services import backup_service as bs

# ── exclude 的 tar 语义 ───────────────────────────────────

@pytest.mark.parametrize("name, pattern, excluded", [
    # 不含 `/` 的 pattern 匹配路径里的任意一段。
    (".openclaw/x/node_modules/pkg/i.js", "node_modules", True),
    (".openclaw/node_modules", "node_modules", True),
    # ……但只匹配整段，不是子串：以前的 `p in name` 会误伤这个。
    (".openclaw/my_node_modules_notes.txt", "node_modules", False),
    # 通配符按段生效。以前 `"*.pyc" in name` 永远为假，这条形同虚设。
    (".openclaw/a/b.pyc", "*.pyc", True),
    (".openclaw/a/b.py", "*.pyc", False),
    # 含 `/` 的 pattern 对整个成员名匹配，`*` 可以跨 `/`。
    (".data-agent/staffos/provider.json",
     "*/staffos/provider.json", True),
    ("./staffos/provider.json", "*/staffos/provider.json", True),
    # 同名目录在别处不该被带走。
    (".data-agent/skills/staffos/provider.json.bak",
     "*/staffos/provider.json", False),
    # 以前的子串匹配会把这个也排除掉（"staffos" 是子串）。
    (".data-agent/skills/staffos_blackboard.md",
     "*/staffos/provider.json", False),
])
def test_tar_excluded_follows_tar_rules(name, pattern, excluded):
    assert bs._tar_excluded(name, (pattern,)) is excluded


def test_tar_excluded_needs_only_one_pattern_to_hit():
    patterns = ("node_modules", "*/staffos/provider.json")
    assert bs._tar_excluded(".data-agent/staffos/provider.json", patterns)
    assert not bs._tar_excluded(".data-agent/agents/main.json", patterns)


# ── 密钥文件的排除 pattern ────────────────────────────────

def test_secret_excludes_cover_both_backup_scopes():
    """整容器备份带数据目录前缀，单 agent 备份 `-C` 进去后成员名以 `./` 开头。"""
    (pattern,) = bs._secret_file_excludes(
        (".data-agent/staffos/provider.json",),
    )
    assert bs._tar_excluded(".data-agent/staffos/provider.json", (pattern,))
    assert bs._tar_excluded("./staffos/provider.json", (pattern,))


def test_secret_exclude_keeps_bare_filename_as_is():
    assert bs._secret_file_excludes(("secrets.json",)) == ("secrets.json",)


def test_dataagent_backup_config_excludes_the_provider_intent():
    dirs, excludes = bs._get_runtime_backup_config("dataagent")

    assert dirs == (".data-agent",)
    assert bs._tar_excluded(
        ".data-agent/staffos/provider.json", excludes,
    )
    # 通用排除项还在。
    assert bs._tar_excluded(".data-agent/x/node_modules/p.js", excludes)
    # 别的配置照常进包 —— 排除的是密钥文件，不是整个平台目录。
    assert not bs._tar_excluded(".data-agent/adapters.json", excludes)


def test_qwenpaw_backup_config_excludes_provider_credentials():
    """QwenPaw 的 provider 凭证是一 provider 一个文件，用通配登记。"""
    dirs, excludes = bs._get_runtime_backup_config("qwenpaw")

    assert dirs == (".qwenpaw",)
    assert bs._tar_excluded(
        ".qwenpaw/.secret/providers/custom/staffos-anthropic.json", excludes,
    )
    assert bs._tar_excluded(
        "./.secret/providers/custom/staffos-openai.json", excludes,
    )


def test_qwenpaw_keeps_the_engines_own_master_key():
    """.master_key 是引擎自己生成的，排掉它引擎就解不开自己加密过的东西。"""
    _, excludes = bs._get_runtime_backup_config("qwenpaw")

    assert not bs._tar_excluded(".qwenpaw/.secret/.master_key", excludes)


def test_qwenpaw_keeps_the_non_secret_files_next_to_the_credentials():
    """同目录下不含密钥的两份，排除它们没收益，只会让恢复更依赖重新下发。"""
    _, excludes = bs._get_runtime_backup_config("qwenpaw")

    assert not bs._tar_excluded(
        ".qwenpaw/.secret/providers/active_model.json", excludes,
    )
    assert not bs._tar_excluded(
        ".qwenpaw/.secret/providers/.staffos_managed.json", excludes,
    )
    # 会话、技能这些照常进包。
    assert not bs._tar_excluded(".qwenpaw/workspaces/default/agent.json", excludes)


def test_runtime_without_secret_files_keeps_default_excludes():
    _, excludes = bs._get_runtime_backup_config("openclaw")

    # openclaw 的密钥与其它运行配置混在 openclaw.json 里，没法整份排除，
    # 所以它不登记 secret_files（见 RuntimeSpec.secret_files 的说明）。
    assert not bs._tar_excluded(".openclaw/openclaw.json", excludes)


def test_hermes_keeps_the_dotenv_users_own_variables_live_in():
    """`.hermes/.env` 里除了平台那个 key 还有用户与引擎自己的变量。

    整份排除会在恢复时把它们一起丢掉——所以排的是拆出去的那份，不是这份。
    """
    _, excludes = bs._get_runtime_backup_config("hermes")

    assert not bs._tar_excluded(".hermes/.env", excludes)


def test_hermes_platform_secret_file_is_excluded():
    """P1-E-4：平台写的 STAFFOS_WP_API_KEY 拆到 .env.staffos，整份可排。"""
    dirs, excludes = bs._get_runtime_backup_config("hermes")

    assert dirs == (".hermes",)
    assert bs._tar_excluded(".hermes/.env.staffos", excludes)
    # 单 agent 备份 `-C` 进数据目录后成员名以 `./` 开头，同样要命中。
    assert bs._tar_excluded("./.env.staffos", excludes)


def test_hermes_secret_exclude_matches_by_exact_tail():
    """排的是「路径以 /.env.staffos 结尾」，不是名字里带这几个字。

    生成的 pattern 是 `*/.env.staffos`，`*` 跨 `/`——所以嵌套一层的同名
    文件也会被排掉。那是这个文件名的语义（叫这个名字的就是平台写的密钥），
    不是误伤；真正要防的是 `.bak` 这类前缀相同、尾巴不同的。
    """
    _, excludes = bs._get_runtime_backup_config("hermes")

    assert not bs._tar_excluded(".hermes/.env.staffos.bak", excludes)
    assert not bs._tar_excluded(".hermes/.env", excludes)
    assert bs._tar_excluded(".hermes/skills/.env.staffos", excludes)


# ── 恢复后重新下发 ────────────────────────────────────────

@pytest.mark.asyncio
async def test_resync_rewrites_secret_files_without_restarting(monkeypatch):
    calls: list[dict] = []

    async def _fake_sync(instance, db, *, restart_runtime_after_write=True):
        calls.append({"restart": restart_runtime_after_write})

    monkeypatch.setattr(
        "app.services.llm_config_service.sync_runtime_llm_config", _fake_sync,
    )

    await bs._resync_secret_files(
        SimpleNamespace(runtime="dataagent", name="inst-1"), db=None,
    )

    # 恢复流程后面还有一次统一重启，这里再重启一遍纯属浪费。
    assert calls == [{"restart": False}]


@pytest.mark.asyncio
async def test_resync_is_a_noop_for_runtimes_without_secret_files(monkeypatch):
    async def _boom(*a, **kw):
        raise AssertionError("不该被调用")

    monkeypatch.setattr(
        "app.services.llm_config_service.sync_runtime_llm_config", _boom,
    )

    await bs._resync_secret_files(
        SimpleNamespace(runtime="openclaw", name="inst-1"), db=None,
    )


@pytest.mark.asyncio
async def test_resync_failure_does_not_abort_the_restore(monkeypatch):
    """数据已经回来了，为一个配置文件把整单恢复判失败不划算。"""
    async def _boom(*a, **kw):
        raise RuntimeError("pod not ready")

    monkeypatch.setattr(
        "app.services.llm_config_service.sync_runtime_llm_config", _boom,
    )

    await bs._resync_secret_files(
        SimpleNamespace(runtime="dataagent", name="inst-1"), db=None,
    )
