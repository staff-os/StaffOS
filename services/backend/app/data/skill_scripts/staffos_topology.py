#!/usr/bin/env python3
"""Query workspace data on compatible StaffOS servers.

Usage:
  python3 staffos_topology.py <action> [options]

Actions:
  get_topology                         Workspace routing data
  get_reachable --instance-id ID       Routing data for one instance
  get_health                           Workspace routing status
  get_message_flow                     Message flow statistics

Environment:
  STAFFOS_API_URL        Backend API base URL
  STAFFOS_TOKEN          Instance proxy_token
  STAFFOS_WORKSPACE_ID   Workspace ID
  STAFFOS_INSTANCE_ID    Current instance ID (for get_reachable default)
"""

from __future__ import annotations

import argparse
import os

from _api_client import api_call, _output


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="staffos_topology", description="Query StaffOS workspace data")
    sub = p.add_subparsers(dest="action", required=True)

    sub.add_parser("get_topology", help="Workspace routing data")

    sp = sub.add_parser("get_reachable", help="Routing data for one instance")
    sp.add_argument("--instance-id", default=os.environ.get("STAFFOS_INSTANCE_ID", ""),
                     help="Instance ID (defaults to STAFFOS_INSTANCE_ID env var)")

    sub.add_parser("get_health", help="Workspace routing status")

    sub.add_parser("get_message_flow", help="Message flow statistics")

    return p


def main() -> None:
    parser = _build_parser()
    args = parser.parse_args()
    action = args.action
    base = "/topology"

    if action == "get_topology":
        _output(api_call("GET", base))

    elif action == "get_reachable":
        iid = args.instance_id
        if not iid:
            from _api_client import _fatal
            _fatal("--instance-id is required (or set STAFFOS_INSTANCE_ID)")
        _output(api_call("GET", f"{base}/reachable?instance_id={iid}"))

    elif action == "get_health":
        _output(api_call("GET", f"{base}/health"))

    elif action == "get_message_flow":
        _output(api_call("GET", f"{base}/message-flow"))


if __name__ == "__main__":
    main()
