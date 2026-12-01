"""实例网关 token 的轮换（P1-E-2 / G6 第二步）与不落明文（P1-E-5）。

先把一个容易被记反的事实钉住：这把 token 是**平台自己签发的**实例级网关凭证，
不是上游供应商密钥。四个引擎的 provider 配置里写的都是它，真值由 llm-proxy 现查
——所以「智能体永远看不到密钥真值」这一条本来就成立。这里补的是另外两半：
**这把 token 能换**，以及**它不以明文躺在库里**。
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.instance import Instance
from app.services import instance_gateway_token as gt


def _instance(**kw) -> Instance:
    return Instance(id=str(uuid.uuid4()), **kw)


# ── 签发 ────────────────────────────────────────────────────


def test_issued_tokens_are_unique_and_prefixed():
    a, b = gt.new_gateway_token(), gt.new_gateway_token()
    assert a != b
    assert a.startswith("staffos-wp-")
    # 列宽是 String(96)，超了会在写库时被截断或报错。
    assert len(a) <= 96


def test_creation_paths_use_the_same_issuer():
    """建实例走同一个入口。

    自己拼字段的话必然有一处漏掉哈希或密文其中一列，而漏了的表现是「这个实例的
    模型请求一律 401」——不是编译期能发现的那种错。
    """
    import inspect

    from app.services import builtin_agents, deploy_service

    for mod in (deploy_service, builtin_agents):
        src = inspect.getsource(mod)
        assert 'f"staffos-wp-{_secrets.token_hex(32)}"' not in src
        assert "instance_gateway_token.issue_fields()" in src
        # 明文列不该再被任何建实例路径写入
        assert "wp_api_key=" not in src


def test_issue_fields_carries_hash_and_ciphertext_only():
    fields = gt.issue_fields()

    assert set(fields) == {"wp_api_key_hash", "wp_api_key_enc"}
    assert len(fields["wp_api_key_hash"]) == 64
    assert fields["wp_api_key_hash"] != fields["wp_api_key_enc"]


def test_ciphertext_round_trips_but_hash_does_not_leak_the_token():
    """密文能还原原值（平台每次同步都要把它重新写进实例文件），哈希不能。"""
    token = gt.new_gateway_token()
    inst = _instance()
    gt.set_gateway_token(inst, token)

    assert gt.gateway_token(inst) == token
    assert token not in inst.wp_api_key_hash
    assert token not in (inst.wp_api_key_enc or "")
    assert inst.wp_api_key is None


def test_same_token_always_hashes_the_same_way():
    """网关是拿收到的 token 现算哈希去查的，加盐就查不到了。"""
    token = gt.new_gateway_token()

    assert gt.token_hash(token) == gt.token_hash(token)
    assert gt.token_hash(token) != gt.token_hash(gt.new_gateway_token())


def test_ciphertext_is_not_deterministic():
    """AES-GCM 每次一个随机 nonce——所以密文列做不了等值查找，哈希列才是查询入口。"""
    from app.core.security import encrypt_sensitive

    token = gt.new_gateway_token()

    assert encrypt_sensitive(token) != encrypt_sensitive(token)


def test_legacy_plaintext_rows_still_resolve():
    """迁移还没跑过的库里，老实例只有明文列。"""
    inst = _instance(wp_api_key="staffos-wp-legacy")

    assert gt.gateway_token(inst) == "staffos-wp-legacy"


# ── 宽限窗口 ────────────────────────────────────────────────


def test_never_rotated_instance_has_no_live_previous():
    assert gt.previous_token_is_live(_instance(wp_api_key_hash="cur")) is False


def test_previous_is_live_inside_the_window():
    inst = _instance(
        wp_api_key_hash="new", wp_api_key_previous_hash="old",
        wp_api_key_rotated_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )
    assert gt.previous_token_is_live(inst) is True


def test_previous_expires_after_the_window():
    inst = _instance(
        wp_api_key_hash="new", wp_api_key_previous_hash="old",
        wp_api_key_rotated_at=(
            datetime.now(timezone.utc) - gt.ROTATION_GRACE - timedelta(seconds=1)
        ),
    )
    assert gt.previous_token_is_live(inst) is False


def test_naive_timestamps_do_not_blow_up():
    """有些库/驱动组合读回来的是 naive datetime，减法会直接抛 TypeError。"""
    inst = _instance(
        wp_api_key_hash="new", wp_api_key_previous_hash="old",
        wp_api_key_rotated_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    assert gt.previous_token_is_live(inst) is True


def test_previous_without_a_timestamp_is_not_live():
    """两列必须成对写，缺了时间戳就无从判断过期——按不接受处理。"""
    inst = _instance(wp_api_key_hash="new", wp_api_key_previous_hash="old")
    assert gt.previous_token_is_live(inst) is False


# ── 轮换 ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_rotate_replaces_the_token_and_keeps_the_old_one(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    gt.set_gateway_token(test_instance_fixture, "staffos-wp-old")
    await db_session.commit()

    new = await gt.rotate(test_instance_fixture, db_session, resync=False)

    assert new != "staffos-wp-old"
    assert gt.gateway_token(test_instance_fixture) == new
    assert test_instance_fixture.wp_api_key_previous_hash == gt.token_hash(
        "staffos-wp-old",
    )
    assert gt.previous_token_is_live(test_instance_fixture) is True


@pytest.mark.asyncio
async def test_rotate_on_an_instance_without_a_token_opens_no_window(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """老数据可能没有 token，此时没有「旧的」要宽限。"""
    test_instance_fixture.wp_api_key = None
    test_instance_fixture.wp_api_key_hash = None
    test_instance_fixture.wp_api_key_enc = None
    await db_session.commit()

    await gt.rotate(test_instance_fixture, db_session, resync=False)

    assert test_instance_fixture.wp_api_key_previous_hash is None
    assert test_instance_fixture.wp_api_key_rotated_at is None


@pytest.mark.asyncio
async def test_rotate_pushes_the_new_token_to_the_runtime(
    db_session: AsyncSession, test_instance_fixture: Instance, monkeypatch,
):
    """换了不下发等于没换：实例还在用旧的，只是库里记了新的。"""
    calls: list[str] = []

    async def _fake_sync(instance, db, **kw):
        calls.append(gt.gateway_token(instance))

    monkeypatch.setattr(
        "app.services.llm_config_service.sync_runtime_llm_config", _fake_sync,
    )
    new = await gt.rotate(test_instance_fixture, db_session)

    assert calls == [new]


@pytest.mark.asyncio
async def test_failed_sync_does_not_roll_the_token_back(
    db_session: AsyncSession, test_instance_fixture: Instance, monkeypatch,
):
    """回滚会让库里的值与实例里的再次分叉，而旧 token 还在宽限期内够用。"""
    gt.set_gateway_token(test_instance_fixture, "staffos-wp-old")
    await db_session.commit()

    async def _boom(instance, db, **kw):
        raise RuntimeError("实例离线")

    monkeypatch.setattr(
        "app.services.llm_config_service.sync_runtime_llm_config", _boom,
    )
    new = await gt.rotate(test_instance_fixture, db_session)

    assert gt.gateway_token(test_instance_fixture) == new
    assert test_instance_fixture.wp_api_key_previous_hash == gt.token_hash(
        "staffos-wp-old",
    )


@pytest.mark.asyncio
async def test_rotating_twice_drops_the_oldest_token(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """只留一代。连着换两次，第一把立刻失效——这正是「撤销」要的效果。"""
    gt.set_gateway_token(test_instance_fixture, "staffos-wp-leaked")
    await db_session.commit()

    first = await gt.rotate(test_instance_fixture, db_session, resync=False)
    await gt.rotate(test_instance_fixture, db_session, resync=False)

    assert test_instance_fixture.wp_api_key_previous_hash == gt.token_hash(first)
    leaked = gt.token_hash("staffos-wp-leaked")
    assert leaked not in (
        test_instance_fixture.wp_api_key_hash,
        test_instance_fixture.wp_api_key_previous_hash,
    )


@pytest.mark.asyncio
async def test_rotate_clears_any_leftover_plaintext(
    db_session: AsyncSession, test_instance_fixture: Instance,
):
    """迁移之后新写入的路径都收在这儿：换一次就把残留的明文清掉。"""
    test_instance_fixture.wp_api_key = "staffos-wp-legacy"
    test_instance_fixture.wp_api_key_hash = None
    test_instance_fixture.wp_api_key_enc = None
    await db_session.commit()

    await gt.rotate(test_instance_fixture, db_session, resync=False)

    assert test_instance_fixture.wp_api_key is None
    assert test_instance_fixture.wp_api_key_previous is None
    # 老实例的明文也要被带进宽限窗口，否则在途请求会立刻 401
    assert test_instance_fixture.wp_api_key_previous_hash == gt.token_hash(
        "staffos-wp-legacy",
    )


# ── 与网关的约定 ────────────────────────────────────────────


def test_engines_never_receive_the_upstream_key():
    """实例配置里写的一律是网关 token。这条一旦被改坏，密钥就漏进实例了。"""
    import inspect

    from app.services import llm_config_service as lcs

    for fn in (
        lcs._build_providers_config,          # openclaw
        lcs._build_hermes_provider_payload,   # hermes
        lcs._build_qwenpaw_provider_payload,  # qwenpaw
    ):
        src = inspect.getsource(fn)
        assert "wp_api_key" in src, fn.__name__
