"""Instance Terminal — 容器 bash 终端 WebSocket 入口。

流程：
    1. 前端调用 POST /instances/{id}/terminal/token 换取 60s 短 token（scope=terminal）
    2. 前端用 ws://.../api/v1/instances/{id}/terminal/ws?token=... 建立 WebSocket
    3. 后端校验 token + editor 及以上权限 + compute_provider=docker
    4. 后端 docker exec + pty 打通容器，双向转发

消息协议：
    Client → Server:
        binary 帧 → 作为 stdin 原样写入 pty
        text  帧 → JSON 控制消息：
            {"type":"resize","rows":24,"cols":80}
            {"type":"ping"}
    Server → Client:
        binary 帧 → pty stdout/stderr 原样输出
        text  帧 → JSON 状态：
            {"type":"ready"}
            {"type":"error","code":"...","message":"..."}
            {"type":"closed","reason":"...","exit_code":0}
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import hooks
from app.core.config import settings
from app.core.deps import async_session_factory, get_db
from app.core.exceptions import ForbiddenError, NotFoundError
from app.core.security import create_access_token, decode_token, get_current_user
from app.models.base import not_deleted
from app.models.instance import Instance
from app.models.instance_member import InstanceRole
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services import instance_member_service
from app.services.terminal.adapter import get_terminal_adapter
from app.services.terminal.docker_exec import (
    TerminalQuotaExceeded,
    TerminalSessionError,
)

logger = logging.getLogger(__name__)

router = APIRouter()


# ── 可选运行时配置（通过 settings 覆盖，默认硬编码） ─────────
def _get_terminal_config() -> dict:
    return {
        "enabled": getattr(settings, "TERMINAL_ENABLED", True),
        "max_sessions_per_instance": getattr(settings, "TERMINAL_MAX_SESSIONS_PER_INSTANCE", 3),
        "max_seconds": getattr(settings, "TERMINAL_MAX_SESSION_SECONDS", 7200),
        "token_ttl_seconds": getattr(settings, "TERMINAL_TOKEN_TTL_SECONDS", 60),
    }


# ── 签发短期 WS Token ────────────────────────────────────

@router.post("/{instance_id}/terminal/token", response_model=ApiResponse[dict])
async def create_terminal_token(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """签发一次性短 token，用于建立终端 WebSocket。"""
    cfg = _get_terminal_config()
    if not cfg["enabled"]:
        raise ForbiddenError("容器终端功能未启用", "errors.terminal.disabled")

    # 权限：editor+
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.editor, db
    )

    instance = (await db.execute(
        select(Instance).where(Instance.id == instance_id, not_deleted(Instance))
    )).scalar_one_or_none()
    if not instance:
        raise NotFoundError("实例不存在", "errors.instance.not_found")

    from app.services.instance_carrier import is_guest
    if is_guest(instance):
        raise ForbiddenError(
            "该智能体与其他智能体共用容器，出于隔离考虑不提供终端",
            "errors.terminal.shared_host_denied",
        )

    # 宿主本身：它是编排里的一个服务，容器名由编排决定，后端按 slug 是 exec 不进去的。
    # 与其让它以「找不到容器」这种模糊的方式失败，不如直接说清楚该去哪儿开终端。
    from app.services import shared_host
    if shared_host.is_service_managed(instance.slug):
        raise ForbiddenError(
            "共享宿主由 docker compose 托管，请在部署机上执行 "
            "docker compose exec shared-host bash",
            "errors.terminal.compose_managed_host",
        )

    adapter = get_terminal_adapter(instance)
    if not adapter or not adapter.supports(instance):
        raise ForbiddenError(
            "该实例的编排方式暂不支持终端",
            "errors.terminal.provider_unsupported",
        )

    token = create_access_token(
        subject=current_user.id,
        extra_claims={"scope": "terminal", "instance_id": instance_id},
        expires_delta=timedelta(seconds=cfg["token_ttl_seconds"]),
    )
    return ApiResponse(data={
        "token": token,
        "expires_in": cfg["token_ttl_seconds"],
        "ws_path": f"/api/v1/instances/{instance_id}/terminal/ws",
    })


# ── WebSocket 端点 ───────────────────────────────────────

async def _resolve_ws_user(token: str, instance_id: str) -> tuple[User, Instance]:
    """校验 token + 权限；返回 user 和 instance。使用独立 session 避免长连接占用连接池。"""
    payload = decode_token(token)
    if payload.get("type") != "access":
        raise PermissionError("token type invalid")
    if payload.get("scope") != "terminal":
        raise PermissionError("token scope invalid")
    # 限制 token 与当前路径的 instance_id 一致，防止横向复用
    if payload.get("instance_id") and payload["instance_id"] != instance_id:
        raise PermissionError("token instance mismatch")

    user_id = payload.get("sub")
    if not user_id:
        raise PermissionError("token sub missing")

    async with async_session_factory() as db:
        user = (await db.execute(
            select(User).where(User.id == user_id, not_deleted(User))
        )).scalar_one_or_none()
        if not user:
            raise PermissionError("user not found")
        db.expunge(user)

        # 权限复查（token 签发后角色可能被下调）
        await instance_member_service.check_instance_access(
            instance_id, user, InstanceRole.editor, db
        )

        instance = (await db.execute(
            select(Instance).where(Instance.id == instance_id, not_deleted(Instance))
        )).scalar_one_or_none()
        if not instance:
            raise PermissionError("instance not found")
        db.expunge(instance)

    return user, instance


@router.websocket("/{instance_id}/terminal/ws")
async def terminal_ws(
    websocket: WebSocket,
    instance_id: str,
    token: str = Query(..., description="短期 terminal token"),
    rows: int = Query(24, ge=1, le=500),
    cols: int = Query(80, ge=1, le=500),
):
    cfg = _get_terminal_config()
    if not cfg["enabled"]:
        await websocket.close(code=4403, reason="terminal disabled")
        return

    # 鉴权
    try:
        user, instance = await _resolve_ws_user(token, instance_id)
    except PermissionError as e:
        logger.info("终端 WS 鉴权失败: instance=%s reason=%s", instance_id, e)
        await websocket.close(code=4401, reason="unauthorized")
        return
    except ForbiddenError:
        await websocket.close(code=4403, reason="forbidden")
        return
    except NotFoundError:
        await websocket.close(code=4404, reason="not found")
        return
    except Exception:
        logger.exception("终端 WS 鉴权异常")
        await websocket.close(code=1011, reason="auth error")
        return

    adapter = get_terminal_adapter(instance)
    if not adapter or not adapter.supports(instance):
        await websocket.close(code=4403, reason="provider unsupported")
        return

    await websocket.accept()

    try:
        session = await adapter.open_session(
            instance,
            rows=rows,
            cols=cols,
            max_sessions=cfg["max_sessions_per_instance"],
            max_seconds=cfg["max_seconds"],
        )
    except TerminalQuotaExceeded as e:
        await websocket.send_text(json.dumps({
            "type": "error",
            "code": "quota_exceeded",
            "message": str(e),
        }))
        await websocket.close(code=4429, reason="quota exceeded")
        return
    except TerminalSessionError as e:
        await websocket.send_text(json.dumps({
            "type": "error",
            "code": "session_error",
            "message": str(e),
        }))
        await websocket.close(code=1011, reason="session error")
        return
    except Exception as e:
        logger.exception("终端会话启动异常: instance=%s", instance_id)
        await websocket.send_text(json.dumps({
            "type": "error",
            "code": "internal",
            "message": str(e) or "内部错误",
        }))
        await websocket.close(code=1011, reason="internal error")
        return

    # 审计：开启
    await hooks.emit(
        "operation_audit",
        action="instance.exec_shell.started",
        target_type="instance", target_id=instance_id,
        actor_id=user.id,
        details={
            "container": instance.slug,
            "compute_provider": instance.compute_provider,
            "rows": rows, "cols": cols,
            "source": "portal",
        },
    )

    await websocket.send_text(json.dumps({"type": "ready"}))

    close_reason = "client_closed"

    async def pump_output() -> None:
        nonlocal close_reason
        try:
            async for chunk in session.read():
                await websocket.send_bytes(chunk)
        except WebSocketDisconnect:
            close_reason = "client_disconnected"
        except Exception:
            logger.exception("终端输出转发异常: instance=%s", instance_id)
            close_reason = "output_error"

    async def pump_input() -> None:
        nonlocal close_reason
        try:
            while True:
                msg = await websocket.receive()
                msg_type = msg.get("type")
                if msg_type == "websocket.disconnect":
                    close_reason = "client_disconnected"
                    return
                if "bytes" in msg and msg["bytes"] is not None:
                    session.write(msg["bytes"])
                elif "text" in msg and msg["text"] is not None:
                    try:
                        data = json.loads(msg["text"])
                    except json.JSONDecodeError:
                        continue
                    if data.get("type") == "resize":
                        try:
                            r = int(data.get("rows", rows))
                            c = int(data.get("cols", cols))
                        except (TypeError, ValueError):
                            continue
                        session.resize(r, c)
                    elif data.get("type") == "ping":
                        try:
                            await websocket.send_text(json.dumps({"type": "pong"}))
                        except Exception:
                            return
        except WebSocketDisconnect:
            close_reason = "client_disconnected"
        except Exception:
            logger.exception("终端输入转发异常: instance=%s", instance_id)
            close_reason = "input_error"

    out_task = asyncio.create_task(pump_output())
    in_task = asyncio.create_task(pump_input())

    try:
        # 任一方向结束则整体退出
        done, pending = await asyncio.wait(
            {out_task, in_task}, return_when=asyncio.FIRST_COMPLETED,
        )
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    finally:
        await session.close(reason=close_reason)
        stats = session.stats
        # 审计：关闭
        await hooks.emit(
            "operation_audit",
            action="instance.exec_shell.closed",
            target_type="instance", target_id=instance_id,
            actor_id=user.id,
            details={
                "container": instance.slug,
                "reason": close_reason,
                "duration_s": stats.get("duration_s"),
                "bytes_in": stats.get("bytes_in"),
                "bytes_out": stats.get("bytes_out"),
                "exit_code": stats.get("exit_code"),
                "source": "portal",
            },
        )
        try:
            await websocket.send_text(json.dumps({
                "type": "closed",
                "reason": close_reason,
                "exit_code": stats.get("exit_code"),
            }))
        except Exception:
            pass
        try:
            await websocket.close()
        except Exception:
            pass
