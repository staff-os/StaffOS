"""把一轮对话的驱动从 HTTP 响应生命周期里解耦出来。

**为什么需要**：工作台一轮对话原先是在 ``StreamingResponse`` 的生成器里同步驱动
的——浏览器一断开，生成器就被 cancel，隧道消费循环随之停摆。2026-09-10 线上实测
的后果：用户发完消息刷新了一下页面，引擎照跑，但平台这边没人接帧了，审批请求送
不出去、5 分钟后被引擎自己按拒绝处理，回复一个字都没落库，``agent_run`` 永远停在
``running``。刷新、切页、网络抖动，代价都是整轮报废。

**怎么解**：生成器交给一个后台 task（"泵"）驱动，它把每一帧 SSE 推进
:class:`RunStreamHub`；HTTP 那边只是这个 hub 的**订阅者**。断开一个订阅者不影响
泵——引擎照常跑完，事件照常经 ``AgentEventEmitter`` 落进 ``agent_run_events``，
用户刷新回来走 ``/runs/{id}/events?since=`` 就能把这一轮接着看下去。

生成器本身一个字都不用改：它还是那个 async generator，只是换了个人驱动。
"""

from __future__ import annotations

import asyncio
import logging
from typing import AsyncGenerator, AsyncIterator

logger = logging.getLogger(__name__)

#: 订阅者掉队时最多缓冲多少帧。到顶后丢最老的：SSE 帧只是"现在长什么样"的投影，
#: 权威副本在 agent_run_events 里，前端刷新一次就能补齐。不设上限的话，一轮几万
#: 个 delta 帧会把内存堆穿——尤其是订阅者已经走了、但还没来得及标记 detached 的
#: 那个窗口。
_MAX_BUFFERED_FRAMES = 2048

#: 关流哨兵。用独有对象而不是 None：None 是合法的帧内容。
_CLOSED = object()


class RunStreamHub:
    """一轮 run 的 SSE 帧广播器，泵在这头写，HTTP 在那头读。

    只服务一个订阅者（一个 ``POST /chat`` 一条 SSE）。订阅者走掉之后 hub 转成
    丢弃模式，泵照常跑到底，只是不再有人接它的帧。
    """

    __slots__ = ("_queue", "_closed", "_detached", "_dropped")

    def __init__(self) -> None:
        self._queue: asyncio.Queue = asyncio.Queue()
        self._closed = False
        self._detached = False
        self._dropped = 0

    @property
    def dropped(self) -> int:
        """因订阅者掉队被丢掉的帧数，只用于日志。"""
        return self._dropped

    def publish(self, frame: str) -> None:
        if self._closed or self._detached:
            return
        if self._queue.qsize() >= _MAX_BUFFERED_FRAMES:
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:  # pragma: no cover - 并发下才可能空
                pass
            self._dropped += 1
        self._queue.put_nowait(frame)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._queue.put_nowait(_CLOSED)

    async def subscribe(self) -> AsyncIterator[str]:
        """读到泵收工为止。调用方（SSE）断开只会走到 finally，不影响泵。"""
        try:
            while True:
                frame = await self._queue.get()
                if frame is _CLOSED:
                    return
                yield frame
        finally:
            # 订阅者不在了：后续帧直接丢，已缓冲的也放掉。泵可能还要跑几十分钟，
            # 留着这些字符串纯粹是占内存。
            self._detached = True
            while not self._queue.empty():
                try:
                    self._queue.get_nowait()
                except asyncio.QueueEmpty:  # pragma: no cover
                    break


#: 泵 task 的强引用。asyncio 只持弱引用，不留一份的话跑到一半可能被 GC 掉。
#: 与 TunnelAdapter._pushed_run_tasks 同样的路数。
_PUMP_TASKS: set[asyncio.Task] = set()


def spawn_pump(
    gen: AsyncGenerator[str, None], hub: RunStreamHub, *, label: str = "",
) -> asyncio.Task:
    """后台驱动 *gen*，把它产出的每一帧推给 *hub*。"""
    task = asyncio.create_task(_pump(gen, hub, label))
    _PUMP_TASKS.add(task)
    task.add_done_callback(_PUMP_TASKS.discard)
    return task


async def _pump(
    gen: AsyncGenerator[str, None], hub: RunStreamHub, label: str,
) -> None:
    try:
        async for frame in gen:
            hub.publish(frame)
    except asyncio.CancelledError:
        # 进程关闭，或调用方主动取消。生成器自己的 CancelledError 分支负责收尾
        # （见 workbench.chat 的 stream），这里只管把 hub 关掉别让订阅者干等。
        raise
    except Exception:  # noqa: BLE001
        # 生成器内部已有 except Exception -> run_error 的兜底，能漏到这里的是
        # 收尾逻辑自身出的问题。吞掉即可：泵没有调用方，抛出去只会变成一条
        # "Task exception was never retrieved"。
        logger.warning("run stream pump failed%s", f" ({label})" if label else "", exc_info=True)
    finally:
        if hub.dropped:
            logger.warning(
                "run stream hub dropped %d frames%s (订阅者掉队)",
                hub.dropped, f" ({label})" if label else "",
            )
        hub.close()
