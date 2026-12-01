"""DockerExecSession — 通过 docker exec + pty 打通容器终端与后端 asyncio loop。

典型用法：
    session = DockerExecSession(container="agent-abc", instance_id="...")
    await session.open(rows=24, cols=80)
    async for chunk in session.read():
        ws.send_bytes(chunk)
    session.write(b"ls -la\\n")
    session.resize(30, 120)
    await session.close()

不直接绑定 WebSocket，便于单元测试 & 未来替换为 K8s exec。
"""

from __future__ import annotations

import asyncio
import errno
import fcntl
import logging
import os
import pty
import signal
import struct
import termios
import time
from typing import AsyncIterator

logger = logging.getLogger(__name__)

# 单次从 pty master 读取的最大字节数
_READ_CHUNK = 4096
# 队列上限，避免浏览器消费慢时无限制堆积
_OUT_QUEUE_MAXSIZE = 256
# terminate 后等待进程退出的秒数
_TERMINATE_GRACE_S = 3.0

# 模块级并发计数 {instance_id: active_sessions}
_active_sessions: dict[str, int] = {}


class TerminalSessionError(Exception):
    """终端会话启动/运行错误。"""


class TerminalQuotaExceeded(TerminalSessionError):
    """单实例并发会话超限。"""


def _acquire_slot(instance_id: str, max_sessions: int) -> None:
    current = _active_sessions.get(instance_id, 0)
    if current >= max_sessions:
        raise TerminalQuotaExceeded(
            f"实例 {instance_id} 已达并发终端会话上限（{max_sessions}）"
        )
    _active_sessions[instance_id] = current + 1


def _release_slot(instance_id: str) -> None:
    current = _active_sessions.get(instance_id, 0)
    if current <= 1:
        _active_sessions.pop(instance_id, None)
    else:
        _active_sessions[instance_id] = current - 1


def get_active_session_count(instance_id: str) -> int:
    return _active_sessions.get(instance_id, 0)


# Shell 回退：兼容没有 bash 的最小镜像（alpine/distroless）
_SHELL_BOOTSTRAP = (
    "if command -v bash >/dev/null 2>&1; then exec bash; else exec sh; fi"
)


class DockerExecSession:
    """一次 docker exec 会话，封装 pty 读写 + 尺寸调整。"""

    __slots__ = (
        "container",
        "instance_id",
        "max_sessions",
        "max_seconds",
        "_proc",
        "_master_fd",
        "_out_queue",
        "_closed",
        "_start_ts",
        "_bytes_in",
        "_bytes_out",
        "_slot_acquired",
        "_read_task",
        "_exit_code",
    )

    def __init__(
        self,
        container: str,
        instance_id: str,
        *,
        max_sessions: int = 3,
        max_seconds: int = 7200,
    ) -> None:
        self.container = container
        self.instance_id = instance_id
        self.max_sessions = max_sessions
        self.max_seconds = max_seconds

        self._proc: asyncio.subprocess.Process | None = None
        self._master_fd: int | None = None
        self._out_queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=_OUT_QUEUE_MAXSIZE)
        self._closed = False
        self._start_ts: float = 0.0
        self._bytes_in = 0
        self._bytes_out = 0
        self._slot_acquired = False
        self._read_task: asyncio.Task | None = None
        self._exit_code: int | None = None

    async def open(self, rows: int = 24, cols: int = 80) -> None:
        """启动 docker exec 子进程并绑定 pty。"""
        if self._proc is not None:
            raise TerminalSessionError("会话已启动，不能重复 open")

        _acquire_slot(self.instance_id, self.max_sessions)
        self._slot_acquired = True

        master_fd, slave_fd = pty.openpty()
        # 初始窗口大小
        try:
            self._ioctl_winsize(master_fd, rows, cols)
        except OSError as e:
            logger.warning("初始化终端尺寸失败: %s", e)

        try:
            proc = await asyncio.create_subprocess_exec(
                "docker", "exec", "-i", "-t",
                self.container,
                "sh", "-c", _SHELL_BOOTSTRAP,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                start_new_session=True,
            )
        except FileNotFoundError as e:
            os.close(master_fd)
            os.close(slave_fd)
            _release_slot(self.instance_id)
            self._slot_acquired = False
            raise TerminalSessionError("后端未安装 docker CLI") from e
        except Exception:
            os.close(master_fd)
            os.close(slave_fd)
            _release_slot(self.instance_id)
            self._slot_acquired = False
            raise

        # 父进程关闭 slave_fd，master_fd 留给我们读写
        os.close(slave_fd)
        # 设置 master 非阻塞，便于 add_reader 回调
        flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
        fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

        self._master_fd = master_fd
        self._proc = proc
        self._start_ts = time.monotonic()

        loop = asyncio.get_running_loop()
        loop.add_reader(master_fd, self._on_readable)

        # 会话超时 watchdog
        self._read_task = asyncio.create_task(self._watchdog())

        logger.info(
            "终端会话已启动: container=%s instance=%s pid=%s",
            self.container, self.instance_id, proc.pid,
        )

    def _on_readable(self) -> None:
        if self._master_fd is None or self._closed:
            return
        try:
            data = os.read(self._master_fd, _READ_CHUNK)
        except OSError as e:
            if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                return
            # pty 关闭（子进程退出）会收到 EIO
            self._out_queue.put_nowait(None)
            return
        if not data:
            # EOF
            self._out_queue.put_nowait(None)
            return
        self._bytes_out += len(data)
        try:
            self._out_queue.put_nowait(data)
        except asyncio.QueueFull:
            logger.warning(
                "终端输出队列已满，丢弃 %d 字节 (instance=%s)",
                len(data), self.instance_id,
            )

    async def read(self) -> AsyncIterator[bytes]:
        """异步迭代 pty 输出。遇到 None 表示 EOF。"""
        while True:
            chunk = await self._out_queue.get()
            if chunk is None:
                return
            yield chunk

    def write(self, data: bytes) -> None:
        if self._master_fd is None or self._closed:
            return
        try:
            os.write(self._master_fd, data)
            self._bytes_in += len(data)
        except OSError as e:
            logger.warning("写入 pty 失败: %s", e)

    def resize(self, rows: int, cols: int) -> None:
        if self._master_fd is None or self._closed:
            return
        try:
            self._ioctl_winsize(self._master_fd, rows, cols)
        except OSError as e:
            logger.warning("调整终端尺寸失败: %s", e)

    @staticmethod
    def _ioctl_winsize(fd: int, rows: int, cols: int) -> None:
        rows = max(1, min(rows, 500))
        cols = max(1, min(cols, 500))
        winsize = struct.pack("HHHH", rows, cols, 0, 0)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)

    async def _watchdog(self) -> None:
        try:
            await asyncio.sleep(self.max_seconds)
        except asyncio.CancelledError:
            return
        if not self._closed:
            logger.info(
                "终端会话超时强制关闭: instance=%s elapsed=%ds",
                self.instance_id, self.max_seconds,
            )
            await self.close(reason="timeout")

    async def close(self, reason: str = "client_closed") -> None:
        if self._closed:
            return
        self._closed = True

        loop = asyncio.get_running_loop()
        if self._master_fd is not None:
            try:
                loop.remove_reader(self._master_fd)
            except Exception:
                pass

        if self._read_task and not self._read_task.done():
            self._read_task.cancel()

        if self._proc is not None and self._proc.returncode is None:
            try:
                # 优先发给整个会话（docker exec 子进程组），否则走父进程
                try:
                    os.killpg(self._proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    self._proc.terminate()
                try:
                    await asyncio.wait_for(self._proc.wait(), timeout=_TERMINATE_GRACE_S)
                except asyncio.TimeoutError:
                    try:
                        os.killpg(self._proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    except PermissionError:
                        self._proc.kill()
                    await self._proc.wait()
            except Exception:
                logger.warning("关闭 docker exec 进程异常", exc_info=True)
            self._exit_code = self._proc.returncode

        if self._master_fd is not None:
            try:
                os.close(self._master_fd)
            except OSError:
                pass
            self._master_fd = None

        # 唤醒可能还在等待的 read()
        try:
            self._out_queue.put_nowait(None)
        except asyncio.QueueFull:
            pass

        if self._slot_acquired:
            _release_slot(self.instance_id)
            self._slot_acquired = False

        logger.info(
            "终端会话已关闭: container=%s instance=%s reason=%s bytes_in=%d bytes_out=%d duration=%.1fs",
            self.container, self.instance_id, reason,
            self._bytes_in, self._bytes_out,
            time.monotonic() - self._start_ts if self._start_ts else 0.0,
        )

    @property
    def stats(self) -> dict:
        return {
            "container": self.container,
            "instance_id": self.instance_id,
            "bytes_in": self._bytes_in,
            "bytes_out": self._bytes_out,
            "duration_s": round(time.monotonic() - self._start_ts, 2) if self._start_ts else 0.0,
            "exit_code": self._exit_code,
        }
