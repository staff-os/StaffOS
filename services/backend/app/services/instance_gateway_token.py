"""实例网关 token（``Instance.wp_api_key``）的签发与轮换。

**这把 token 是什么**：平台自己签发的、实例级的 LLM 网关凭证。实例配置里写的
一律是它，上游供应商密钥的真值由 ``services/llm-proxy`` 按 instance+provider 现查
（``OrgLlmKey`` / ``UserLlmKey``），**从来不进实例**。四个引擎的 provider 配置都是
这么写的，见 ``llm_config_service`` 里的 ``_build_*_provider_payload``。

**为什么要能轮换**：一把长期有效、从不更换的 bearer，一旦泄漏（备份包、日志、
容器里的一次 `cat`）就只能重建实例。轮换让它变成可撤销的。

**宽限窗口**：新 token 写进实例配置后，引擎要重启进程才会读到；这中间在途的模型
请求还拿着旧的那把。所以旧 token 在 ``ROTATION_GRACE`` 内继续被网关接受，之后
自动失效——不用再跑一次清理作业，判据是 ``wp_api_key_rotated_at`` 这个时间戳。

**为什么不是 ``InstanceApiKey`` 那样的纯哈希存储**：那张表的 token 平台只需要
**校验**，所以存哈希、明文只在创建时露一次。这把不一样——每次配置同步都要把它
**重新写进**实例文件，平台必须能复现原值。同一个词「密钥」，两种用途。

所以落成两列（P1-E-5）：``wp_api_key_hash`` 供网关按收到的 token 查实例，
``wp_api_key_enc`` 供平台复现原值。明文列保留但不再写入，老数据由迁移就地转换
后清空。**上线次序**：llm-proxy 必须先于后端的这次迁移上线——迁移把明文清掉之后，
只认明文列的旧版网关会查不到任何实例。
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decrypt_sensitive, encrypt_sensitive
from app.models.instance import Instance

logger = logging.getLogger(__name__)

#: 旧 token 在轮换后仍被接受的时长。
#:
#: 覆盖的是「写配置 → 重启引擎 → 新进程带着新 token 发第一个请求」这一段，外加
#: 那一刻还在途的长响应。引擎重启是秒级的，15 分钟留得很宽——宽限期长一点的代价
#: 只是「泄漏的旧 token 多活一会儿」，而窗口不够长的代价是正在跑的一轮直接 401。
ROTATION_GRACE = timedelta(minutes=15)

#: token 前缀。网关按整串比对，前缀只为在日志与配置文件里一眼认出它是什么。
_PREFIX = "staffos-wp-"


def new_gateway_token() -> str:
    """签发一把新的实例网关 token。

    与 ``deploy_service`` / ``builtin_agents`` 建实例时用的是同一个格式，
    轮换出来的 token 和初次签发的没有区别。
    """
    return f"{_PREFIX}{secrets.token_hex(32)}"


def token_hash(token: str) -> str:
    """网关按这个值查实例。sha256 够了——token 是 64 位十六进制的随机串，

    不存在字典攻击的空间，加盐反而让「按 token 查」这件事做不成。
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_fields() -> dict[str, str]:
    """新实例的网关 token 字段，直接展进 ``Instance(...)``。

    建实例的地方有三处（部署、克隆、内置智能体），各自拼一遍必然漏掉其中一列，
    而漏了的表现是「这个实例的模型请求一律 401」——所以只留这一个入口。
    """
    token = new_gateway_token()
    return {"wp_api_key_hash": token_hash(token), "wp_api_key_enc": encrypt_sensitive(token)}


def gateway_token(instance: Instance) -> str:
    """取出这个实例的网关 token 原值。

    密文列为空时回落到明文列：迁移还没跑过的库里老实例是那个形态。
    """
    if instance.wp_api_key_enc:
        return decrypt_sensitive(instance.wp_api_key_enc)
    return instance.wp_api_key or ""


def set_gateway_token(instance: Instance, token: str) -> None:
    """写入一把 token（哈希 + 密文）。明文列不再写。"""
    instance.wp_api_key_hash = token_hash(token)
    instance.wp_api_key_enc = encrypt_sensitive(token)


def previous_token_is_live(instance: Instance, *, now: datetime | None = None) -> bool:
    """上一把 token 是否还在宽限期内。

    ``wp_api_key_rotated_at`` 为空表示这个实例从来没轮换过 —— 此时上一把 token
    的那几列也应该是空的，返回 False。
    """
    rotated_at = instance.wp_api_key_rotated_at
    has_previous = bool(instance.wp_api_key_previous_hash or instance.wp_api_key_previous)
    if not has_previous or rotated_at is None:
        return False
    if rotated_at.tzinfo is None:
        rotated_at = rotated_at.replace(tzinfo=timezone.utc)
    return (now or datetime.now(timezone.utc)) - rotated_at < ROTATION_GRACE


async def rotate(
    instance: Instance, db: AsyncSession, *, resync: bool = True,
) -> str:
    """给实例换一把新的网关 token，返回新值。

    ``resync=True`` 时顺手把新 token 写进实例的 provider 配置并重启引擎进程
    ——**不重建 Pod**：改的是数据目录里的配置文件，不是 Deployment。这正是
    G6 第二步那条「轮换密钥不需要重建 Pod」的验收。

    ``resync=False`` 留给调用方要在同一批次里改别的配置、打算最后统一同步的场景
    （克隆与恢复链路就是这样）。

    下发失败**不回滚 token**：回滚会让库里的值与实例里的值再次分叉，而且旧 token
    还在宽限期内，实例继续用它跑得下去。调用方重试一次同步即可。
    """
    old_hash = instance.wp_api_key_hash or (
        token_hash(instance.wp_api_key) if instance.wp_api_key else None
    )
    old_enc = instance.wp_api_key_enc or (
        encrypt_sensitive(instance.wp_api_key) if instance.wp_api_key else None
    )
    set_gateway_token(instance, new_gateway_token())
    # 从没签发过的实例（老数据）没有旧 token 可留，此时不开宽限窗口。
    instance.wp_api_key_previous_hash = old_hash
    instance.wp_api_key_previous_enc = old_enc
    # 轮换顺手把这个实例的明文清掉——迁移没覆盖到的新写入路径都收在这儿了。
    instance.wp_api_key = None
    instance.wp_api_key_previous = None
    instance.wp_api_key_rotated_at = datetime.now(timezone.utc) if old_hash else None
    await db.flush()

    if resync:
        from app.services.llm_config_service import sync_runtime_llm_config

        try:
            await sync_runtime_llm_config(instance, db)
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "网关 token 已轮换但下发失败，实例仍在用旧 token 的宽限期: "
                "instance=%s err=%s", instance.id, e,
            )
    logger.info("网关 token 已轮换: instance=%s", instance.id)
    return gateway_token(instance)
