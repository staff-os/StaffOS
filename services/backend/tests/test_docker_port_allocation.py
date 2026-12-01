"""Docker 宿主端口分配：排除宿主机上已发布端口（含残留容器）。"""

from app.services.deploy_service import _parse_published_host_ports


def test_parse_published_host_ports_basic():
    # 典型 docker ps Ports 列输出（一行一个容器）
    output = (
        "0.0.0.0:13001->3000/tcp, :::13001->3000/tcp\n"
        "0.0.0.0:13002->3000/tcp\n"
    )
    assert _parse_published_host_ports(output) == {13001, 13002}


def test_parse_published_host_ports_ignores_unpublished_and_blank():
    # 未发布端口（无 host:port-> 映射）与空行应忽略
    output = "3000/tcp\n\n  \n0.0.0.0:13005->3000/tcp\n"
    assert _parse_published_host_ports(output) == {13005}


def test_parse_published_host_ports_empty():
    assert _parse_published_host_ports("") == set()
