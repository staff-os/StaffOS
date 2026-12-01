"""群聊在途投递的取消登记处（进程内）。

单聊那条路有 ``agent_run_registry`` 兜着：一次执行有 ``run_id``，取消就照它发信号。
群聊没有 run —— 一条群消息经 message_bus 扇出到若干成员，每个成员是一次独立的隧道
chat 请求，维度是 ``(workspace_id, request_id)``。所以另起一处登记，而不是往
``agent_run_registry`` 里塞一个并不存在的 run。

与它一样只活在进程内（单 API worker 假设，见 ``agent_run_registry`` 的说明）：
多 worker 时别的进程上的投递停不掉，这与单聊现状一致，等真要横向扩再一起外置。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field


@dataclass(slots=True)
class Delivery:
    """一次在途的群聊投递。``cancel`` 由流式循环轮询，置位即收尾。"""

    workspace_id: str
    instance_id: str
    agent_name: str
    request_id: str
    cancel: asyncio.Event = field(default_factory=asyncio.Event)


class WorkspaceDeliveryRegistry:
    def __init__(self) -> None:
        # workspace_id -> request_id -> Delivery。
        # 二级键用 request_id 而不是 instance_id：同一位员工可能同时被两条线程
        # 叫到（用户 @ 的一条 + 同事协作转来的一条），按实例登记会互相覆盖，
        # 停止时就漏掉一条。
        self._by_ws: dict[str, dict[str, Delivery]] = {}

    def register(
        self,
        workspace_id: str,
        instance_id: str,
        request_id: str,
        *,
        agent_name: str = "",
    ) -> Delivery:
        delivery = Delivery(
            workspace_id=workspace_id,
            instance_id=instance_id,
            agent_name=agent_name,
            request_id=request_id,
        )
        self._by_ws.setdefault(workspace_id, {})[request_id] = delivery
        return delivery

    def unregister(self, workspace_id: str, request_id: str) -> None:
        """投递结束就摘掉 —— 留在台上的话，下一次停止会对着一个已经结束的
        request_id 发 CHAT_CANCEL，白跑一趟还污染日志。"""
        bucket = self._by_ws.get(workspace_id)
        if bucket is None:
            return
        bucket.pop(request_id, None)
        if not bucket:
            self._by_ws.pop(workspace_id, None)

    def active(self, workspace_id: str) -> list[Delivery]:
        return list(self._by_ws.get(workspace_id, {}).values())

    def signal_cancel_all(self, workspace_id: str) -> list[Delivery]:
        """给这个群里所有在途投递发取消信号，返回被停下的那些。

        只置位，不摘登记：CHAT_CANCEL 还要拿着 ``request_id`` 发出去，摘记的活
        留给各自投递自己的 finally，免得两边抢着清。
        """
        stopped = self.active(workspace_id)
        for d in stopped:
            d.cancel.set()
        return stopped


# 模块级单例；与 agent_run_registry 同一套用法。
workspace_delivery_registry = WorkspaceDeliveryRegistry()
