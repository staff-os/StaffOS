"""TerminalAdapter — 按 compute_provider 分发容器终端实现。

当前仅 Docker 落地，K8s 预留扩展点。后续若要支持 K8s pod exec，
只需补全 K8sTerminalAdapter.open_session 即可，路由层无需改动。
"""

from __future__ import annotations

import logging
from typing import Protocol, runtime_checkable

from app.models.instance import Instance

from .docker_exec import DockerExecSession, TerminalSessionError

logger = logging.getLogger(__name__)


@runtime_checkable
class TerminalSession(Protocol):
    """终端会话统一接口：供 WebSocket 层驱动。"""

    async def open(self, rows: int = 24, cols: int = 80) -> None: ...
    def read(self): ...  # AsyncIterator[bytes]
    def write(self, data: bytes) -> None: ...
    def resize(self, rows: int, cols: int) -> None: ...
    async def close(self, reason: str = "client_closed") -> None: ...

    @property
    def stats(self) -> dict: ...


class TerminalAdapter:
    """终端适配器抽象。"""

    provider: str = ""

    def supports(self, instance: Instance) -> bool:
        raise NotImplementedError

    async def open_session(
        self,
        instance: Instance,
        *,
        rows: int = 24,
        cols: int = 80,
        max_sessions: int = 3,
        max_seconds: int = 7200,
    ) -> TerminalSession:
        raise NotImplementedError


class DockerTerminalAdapter(TerminalAdapter):
    """Docker 实现：通过 docker exec + pty。"""

    provider = "docker"

    def supports(self, instance: Instance) -> bool:
        # 客居实例共用宿主容器，开进去的 shell 看得见同容器里其它租户的
        # 工作区。不做「解析到宿主」处理，直接不给终端。
        from app.services.instance_carrier import is_guest

        return instance.compute_provider == "docker" and not is_guest(instance)

    async def open_session(
        self,
        instance: Instance,
        *,
        rows: int = 24,
        cols: int = 80,
        max_sessions: int = 3,
        max_seconds: int = 7200,
    ) -> TerminalSession:
        container = instance.slug
        if not container:
            raise TerminalSessionError("实例缺少 slug，无法定位 Docker 容器")
        session = DockerExecSession(
            container=container,
            instance_id=instance.id,
            max_sessions=max_sessions,
            max_seconds=max_seconds,
        )
        await session.open(rows=rows, cols=cols)
        return session


class K8sTerminalAdapter(TerminalAdapter):
    """K8s 占位实现：当前不支持，预留扩展点。"""

    provider = "k8s"

    def supports(self, instance: Instance) -> bool:
        return False

    async def open_session(
        self,
        instance: Instance,
        *,
        rows: int = 24,
        cols: int = 80,
        max_sessions: int = 3,
        max_seconds: int = 7200,
    ) -> TerminalSession:
        raise NotImplementedError("K8s 终端尚未实现")


_DOCKER_ADAPTER = DockerTerminalAdapter()
_K8S_ADAPTER = K8sTerminalAdapter()


def get_terminal_adapter(instance: Instance) -> TerminalAdapter | None:
    """按实例 compute_provider 返回适配器；不支持时返回 None。"""
    if instance.compute_provider == "docker":
        return _DOCKER_ADAPTER
    if instance.compute_provider == "k8s":
        # 预留：目前 supports() 返回 False，上层据此拒绝
        return _K8S_ADAPTER
    return None


def is_terminal_supported(instance: Instance) -> bool:
    adapter = get_terminal_adapter(instance)
    return bool(adapter and adapter.supports(instance))
