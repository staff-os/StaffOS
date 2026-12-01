#!/usr/bin/env python3
"""PR 元数据检查（对应 AGENTS.md「Git 规范」）。

1. PR 标题格式：<type>(<scope>): <中文描述>，scope 可选，描述必须含中文
2. PR 内任何提交的 message 都不得包含 Co-authored-by

CI 通过环境变量传参，避免把 PR 标题拼进 shell 命令：
    PR_TITLE、PR_BASE_SHA、PR_HEAD_SHA
本地可用参数：
    python scripts/check_pr_metadata.py --title "fix(deploy): 修复超时" --range origin/main..HEAD
"""

import argparse
import os
import re
import subprocess
import sys

TYPES = ("feat", "fix", "docs", "style", "refactor", "perf", "test", "chore", "revert", "build")
TITLE_RE = re.compile(rf"^({'|'.join(TYPES)})(\([^()\s]+\))?: (?P<subject>\S.*)$")
CJK_RE = re.compile(r"[一-鿿]")
CO_AUTHOR_RE = re.compile(r"^\s*co-authored-by\s*:", re.IGNORECASE | re.MULTILINE)


def check_title(title: str) -> list[str]:
    match = TITLE_RE.match(title.strip())
    if not match:
        return [
            f"PR 标题格式不符：{title!r}\n"
            f"  应为 <type>(<scope>): <中文描述>，type 取 {' / '.join(TYPES)}，scope 可选"
        ]
    if not CJK_RE.search(match.group("subject")):
        return [f"PR 标题描述必须使用中文：{title!r}"]
    return []


def check_commits(rev_range: str) -> list[str]:
    out = subprocess.run(
        ["git", "log", "--no-merges", "--format=%H%x00%B%x1e", rev_range],
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8", errors="replace")
    errors: list[str] = []
    for record in out.split("\x1e"):
        record = record.strip()
        if not record:
            continue
        sha, _, body = record.partition("\0")
        if CO_AUTHOR_RE.search(body):
            errors.append(f"提交 {sha[:12]} 的 message 含 Co-authored-by，请移除后重新提交")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--title", default=os.environ.get("PR_TITLE"))
    default_range = None
    if os.environ.get("PR_BASE_SHA") and os.environ.get("PR_HEAD_SHA"):
        default_range = f"{os.environ['PR_BASE_SHA']}..{os.environ['PR_HEAD_SHA']}"
    parser.add_argument("--range", dest="rev_range", default=default_range)
    args = parser.parse_args()

    if args.title is None and args.rev_range is None:
        parser.error("需要 --title 或 --range（或对应环境变量）")

    errors: list[str] = []
    if args.title is not None:
        errors += check_title(args.title)
    if args.rev_range is not None:
        errors += check_commits(args.rev_range)

    if errors:
        for error in errors:
            print(error)
        return 1
    print("PR metadata check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
