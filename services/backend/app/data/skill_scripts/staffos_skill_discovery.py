#!/usr/bin/env python3
"""StaffOS Skill Discovery Tool -- search the skill market and request learning.

Usage:
  python3 staffos_skill_discovery.py <action> [options]

Actions:
  search [--keyword TEXT] [--tag TAG] [--category CAT]  Search skills
  get_detail --skill-id ID                              Get skill details
  get_tags                                             List available tags
  get_featured [--limit N]                             Get featured skills
  request_learning --skill-slug SLUG [--instance-id ID]  Request skill installation
  list_installed [--instance-id ID]                    List installed skills

Environment:
  STAFFOS_API_URL        Backend API base URL
  STAFFOS_TOKEN          Instance proxy_token
  STAFFOS_WORKSPACE_ID   Workspace ID
  STAFFOS_INSTANCE_ID    Current instance ID (for request_learning default)
"""

from __future__ import annotations

import argparse
import os

from _api_client import api_call, _output, _fatal


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="staffos_skill_discovery", description="StaffOS Skill Discovery Tool")
    sub = p.add_subparsers(dest="action", required=True)

    default_iid = os.environ.get("STAFFOS_INSTANCE_ID", "")

    sp = sub.add_parser("search", help="Search skills")
    sp.add_argument("--keyword")
    sp.add_argument("--tag")
    sp.add_argument("--category")
    sp.add_argument("--sort", default="popularity")
    sp.add_argument("--page", type=int, default=1)
    sp.add_argument("--page-size", type=int, default=20)

    sp = sub.add_parser("get_detail", help="Get skill details")
    sp.add_argument("--skill-id", required=True)

    sub.add_parser("get_tags", help="List available tags")

    sp = sub.add_parser("get_featured", help="Get featured skills")
    sp.add_argument("--limit", type=int, default=10)

    sp = sub.add_parser("request_learning", help="Request skill installation on your instance")
    sp.add_argument("--skill-slug", required=True)
    sp.add_argument("--instance-id", default=default_iid)

    sp = sub.add_parser("list_installed", help="List installed skills")
    sp.add_argument("--instance-id", default=default_iid)

    return p


def main() -> None:
    parser = _build_parser()
    args = parser.parse_args()
    action = args.action

    if action == "search":
        params = [f"sort={args.sort}", f"page={args.page}", f"page_size={args.page_size}"]
        if args.keyword:
            params.append(f"keyword={args.keyword}")
        if args.tag:
            params.append(f"tag={args.tag}")
        if args.category:
            params.append(f"category={args.category}")
        qs = "&".join(params)
        _output(api_call("GET", f"/skills?{qs}", ws=False))

    elif action == "get_detail":
        _output(api_call("GET", f"/skills/{args.skill_id}", ws=False))

    elif action == "get_tags":
        _output(api_call("GET", "/skills/tags", ws=False))

    elif action == "get_featured":
        _output(api_call("GET", f"/skills/featured?limit={args.limit}", ws=False))

    elif action == "request_learning":
        iid = args.instance_id
        if not iid:
            _fatal("--instance-id is required (or set STAFFOS_INSTANCE_ID)")
        _output(api_call("POST", f"/instances/{iid}/skills/install", {"skill_slug": args.skill_slug}, ws=False))

    elif action == "list_installed":
        iid = args.instance_id
        if not iid:
            _fatal("--instance-id is required (or set STAFFOS_INSTANCE_ID)")
        _output(api_call("GET", f"/instances/{iid}/skills", ws=False))


if __name__ == "__main__":
    main()
