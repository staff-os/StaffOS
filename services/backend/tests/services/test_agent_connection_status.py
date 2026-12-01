"""AI 员工「能不能对话」的判定 —— 列表页状态点与会话内输入框锁的共同依据。

这个函数只要判错一次，用户看到的就是两种糟糕结果之一：明明能用却画成红点
（没人敢点），或者明明连不上却画成绿点（点进去发不出消息，还是得自己猜）。
所以三档的边界逐个钉死。
"""

from app.models.instance import InstanceStatus
from app.services.workbench_service import derive_connection_status


def test_tunnel_connected_wins_over_everything():
    """隧道连着就是能对话，DB 里那些状态字段再难看也不算数（它们更新有延迟）。"""
    assert derive_connection_status(InstanceStatus.failed, "unhealthy", True) == "ready"
    assert derive_connection_status(InstanceStatus.running, "unknown", True) == "ready"


def test_healthy_running_is_ready_without_tunnel():
    """巡检说健康就够：隧道客户端按需重连，发消息前还有 12s 的等待兜底。"""
    assert derive_connection_status(InstanceStatus.running, "healthy", False) == "ready"


def test_unhealthy_running_is_offline_not_connecting():
    """用户抱怨的那批「点进去发不出消息」的智能体正是这一档。

    客居实例（内置智能体那批共享宿主的 agent）没有自己的容器可探，健康巡检
    直接拿隧道当信号，所以 unhealthy 就等于隧道断了 —— 把它混进「启动中」，
    这些智能体会永远显示成马上就好，而它们其实一直不会好。
    """
    assert derive_connection_status(InstanceStatus.running, "unhealthy", False) == "offline"


def test_running_but_unprobed_is_connecting():
    """探针还没定论（含部署宽限期内被软化成 unknown 的）：让前端继续等，别先报故障。"""
    assert derive_connection_status(InstanceStatus.running, "unknown", False) == "connecting"
    assert derive_connection_status(InstanceStatus.running, None, False) == "connecting"


def test_transitional_states_are_connecting():
    for status in (
        InstanceStatus.creating,
        InstanceStatus.pending,
        InstanceStatus.deploying,
        InstanceStatus.restarting,
        InstanceStatus.updating,
        InstanceStatus.rebuilding,
        InstanceStatus.restoring,
        InstanceStatus.learning,
    ):
        assert derive_connection_status(status, "unhealthy", False) == "connecting", status


def test_terminal_states_are_offline():
    for status in (InstanceStatus.failed, InstanceStatus.deleting):
        assert derive_connection_status(status, "healthy", False) == "offline", status
