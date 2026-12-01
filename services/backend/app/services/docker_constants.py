"""Docker deployment constants."""

import json
import logging
import os
import subprocess
from pathlib import Path, PurePosixPath, PureWindowsPath

logger = logging.getLogger(__name__)

DOCKER_BASE_PORT = 13000
_DEFAULT_DOCKER_DATA_DIR = str(Path.home() / ".staffos" / "docker-instances")

# 后端进程自己看到的数据目录。容器里由 compose 固定挂到 /staffos-data。
DOCKER_DATA_DIR = Path(os.environ.get(
    "DOCKER_DATA_DIR",
    _DEFAULT_DOCKER_DATA_DIR,
))

# 后端容器内的挂载点，反查宿主机真实路径时按它匹配
_CONTAINER_DATA_MOUNT = "/staffos-data"


def _is_absolute_host_path(path: str) -> bool:
    """这个路径在宿主机上是不是绝对路径（POSIX 与 Windows 两种写法都算）。"""
    if not path:
        return False
    return PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute()


def _mount_source_from_self(target: str) -> str:
    """从后端自己的容器挂载表里反查 ``target`` 对应的宿主机路径。

    ``DOCKER_HOST_DATA_DIR`` 是后端给**自建容器**写 bind source 用的，那条路径由
    宿主机的 docker daemon 解释，必须是绝对路径。而 compose 里把数据目录归拢到
    ``./volumes/instances`` 之后，传进来的是相对路径——compose 只会把 bind source
    解析成绝对，environment 里的字符串原样透传。

    与其要求运维在 .env 里把同一个目录的绝对路径再写一遍（写错就是新建的智能体
    容器挂到空目录上，且没有任何报错），不如直接问 docker：后端容器的
    ``/staffos-data`` 挂的是宿主机哪儿。

    取不到就返回空串，调用方回落到原值。
    """
    container = os.environ.get("HOSTNAME", "").strip()
    if not container:
        return ""
    try:
        out = subprocess.run(
            ["docker", "inspect", "--format", "{{json .Mounts}}", container],
            capture_output=True, timeout=10, check=False,
        )
        if out.returncode != 0:
            return ""
        mounts = json.loads(out.stdout.decode() or "[]")
    except Exception:  # noqa: BLE001 — 没有 docker / 不在容器里都走回落
        return ""
    if not isinstance(mounts, list):
        return ""
    for m in mounts:
        if isinstance(m, dict) and m.get("Destination") == target:
            return str(m.get("Source") or "")
    return ""


def _resolve_host_data_dir() -> str:
    configured = os.environ.get(
        "DOCKER_HOST_DATA_DIR",
        os.environ.get("DOCKER_DATA_DIR", _DEFAULT_DOCKER_DATA_DIR),
    )
    if _is_absolute_host_path(configured):
        return configured

    resolved = _mount_source_from_self(_CONTAINER_DATA_MOUNT)
    if resolved:
        logger.info(
            "DOCKER_HOST_DATA_DIR=%r 是相对路径，已从容器挂载表反查为 %r",
            configured, resolved,
        )
        return resolved

    logger.warning(
        "DOCKER_HOST_DATA_DIR=%r 是相对路径，且未能从容器挂载表反查到宿主机路径。"
        "新建的独占容器会按这个值拼 bind source，多半挂不上——"
        "请在 .env 里把 STAFFOS_DATA_DIR 设为宿主机绝对路径。",
        configured,
    )
    return configured


DOCKER_HOST_DATA_DIR = _resolve_host_data_dir()
