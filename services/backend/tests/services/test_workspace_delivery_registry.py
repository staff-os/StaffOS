"""群聊「停止」按钮的登记处语义。

要点都是停止那一刻会踩到的：同一位员工可能同时挂着两条投递（用户 @ 的一条 +
同事协作转来的一条），一把停必须两条都停；已经结束的投递不能留在台上，否则下次
停止会对着一个死 request_id 发 CHAT_CANCEL。
"""
import pytest

from app.services.workspace_delivery_registry import WorkspaceDeliveryRegistry


@pytest.mark.asyncio
async def test_cancel_all_stops_every_in_flight_delivery_of_the_workspace():
    reg = WorkspaceDeliveryRegistry()
    a = reg.register("ws-1", "inst-a", "req-1", agent_name="数据分析师")
    b = reg.register("ws-1", "inst-b", "req-2", agent_name="文档专员")
    other = reg.register("ws-2", "inst-a", "req-3")

    stopped = reg.signal_cancel_all("ws-1")

    assert {d.request_id for d in stopped} == {"req-1", "req-2"}
    assert a.cancel.is_set() and b.cancel.is_set()
    # 停的是「当前这个群」，别的群不受影响
    assert not other.cancel.is_set()


@pytest.mark.asyncio
async def test_same_instance_can_hold_two_deliveries():
    # 按 instance_id 登记的话后一条会盖掉前一条，停止时漏掉一条还在跑的活。
    reg = WorkspaceDeliveryRegistry()
    first = reg.register("ws-1", "inst-a", "req-1")
    second = reg.register("ws-1", "inst-a", "req-2")

    reg.signal_cancel_all("ws-1")

    assert first.cancel.is_set() and second.cancel.is_set()


@pytest.mark.asyncio
async def test_unregister_removes_finished_delivery():
    reg = WorkspaceDeliveryRegistry()
    reg.register("ws-1", "inst-a", "req-1")
    reg.unregister("ws-1", "req-1")

    assert reg.active("ws-1") == []
    assert reg.signal_cancel_all("ws-1") == []


@pytest.mark.asyncio
async def test_cancel_all_keeps_registration_for_the_tunnel_cancel():
    # 端点还要拿着 request_id 发 CHAT_CANCEL，所以置位不摘记 —— 摘记是各自投递
    # 自己 finally 的活。
    reg = WorkspaceDeliveryRegistry()
    reg.register("ws-1", "inst-a", "req-1")
    reg.signal_cancel_all("ws-1")

    assert [d.request_id for d in reg.active("ws-1")] == ["req-1"]
