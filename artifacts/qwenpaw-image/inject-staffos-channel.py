#!/usr/bin/env python3
"""确保 staffos tunnel 渠道在 QwenPaw 主 agent 的 agent.json 中启用。

QwenPaw 的渠道由 per-agent 的 ``agent.json`` 决定，而非根 ``config.json``。
agent.json 在容器首次启动后由 QwenPaw 自动生成，仅包含内置渠道，不含插件
注册的 staffos 渠道，导致 tunnel 客户端从不启动、实例在工作台表现为
「未连接」。

一个 StaffOS 实例只有一个 instance_id，tunnel 只允许一条连接：后端在
新连接到来时会用 4010「replaced」踢掉旧连接。因此只能让 **单个** agent 启用
staffos 渠道——若多个 agent 各自拉起 tunnel 客户端，会用同一 instance_id
互相踢，陷入无限重连循环。StaffOS 的 qwenpaw 集成按单 agent 部署设计
（后端约定主 agent 即 ``default``，见 qwenpaw_session._list_workspace_dirs），
故仅向 config.json 声明的 active_agent（默认 ``default``）注入渠道。

写回后 QwenPaw 的 AgentConfigWatcher 会在下个轮询周期热重载该 agent 并拉起
tunnel 渠道。

用法：
  inject-staffos-channel.py --once           扫描一遍后退出（前台）
  inject-staffos-channel.py --watch SECONDS   轮询指定秒数，注入首启生成的 agent.json（后台）
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

POLL_INTERVAL_S = 2.0
_DEFAULT_AGENT = "default"


def _ensure_staffos_enabled(path: Path) -> bool:
    """在 path 指向的 JSON 配置里补齐 channels.staffos.enabled。

    仅当发生实际变更时写回并返回 True，保证幂等、避免无谓的 mtime 变化触发
    多余的热重载。解析失败时跳过（返回 False）。
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[inject-staffos] 跳过 {path}: {exc}")
        return False

    if not isinstance(raw, dict):
        print(f"[inject-staffos] 跳过 {path}: 根节点不是对象")
        return False

    channels = raw.get("channels")
    if not isinstance(channels, dict):
        channels = {}
        raw["channels"] = channels

    staffos = channels.get("staffos")
    if not isinstance(staffos, dict):
        staffos = {}
        channels["staffos"] = staffos

    if "enabled" in staffos:
        return False

    staffos["enabled"] = True
    try:
        path.write_text(
            json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        print(f"[inject-staffos] 写回 {path} 失败: {exc}")
        return False

    print(f"[inject-staffos] 已启用 channels.staffos: {path}")
    return True


def _resolve_target_agent(config_path: Path) -> str:
    """从 config.json 解析承载 tunnel 的主 agent，缺省回退 ``default``。"""
    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _DEFAULT_AGENT
    agents = cfg.get("agents") if isinstance(cfg, dict) else None
    if not isinstance(agents, dict):
        return _DEFAULT_AGENT
    target = agents.get("active_agent") or agents.get("default_agent")
    return target if isinstance(target, str) and target else _DEFAULT_AGENT


def _scan_once(working_dir: Path) -> None:
    config_path = working_dir / "config.json"
    if config_path.exists():
        _ensure_staffos_enabled(config_path)

    target = _resolve_target_agent(config_path)
    agent_json = working_dir / "workspaces" / target / "agent.json"
    if agent_json.exists():
        _ensure_staffos_enabled(agent_json)


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--once", action="store_true")
    group.add_argument("--watch", type=float, metavar="SECONDS")
    args = parser.parse_args()

    working_dir = Path(
        os.environ.get("QWENPAW_WORKING_DIR", "/root/.qwenpaw")
    )

    if args.once:
        _scan_once(working_dir)
        return 0

    deadline = time.monotonic() + args.watch
    while time.monotonic() < deadline:
        _scan_once(working_dir)
        time.sleep(POLL_INTERVAL_S)
    return 0


if __name__ == "__main__":
    sys.exit(main())
