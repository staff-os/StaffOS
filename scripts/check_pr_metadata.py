#!/usr/bin/env python3
"""PR 元数据检查（对应 AGENTS.md「Git 规范」）。

1. PR 标题格式：<type>(<scope>): <中文描述>，scope 可选，描述必须含中文
2. PR 内任何提交的 message 都不得包含 Co-authored-by
3. 本地 commit-msg 钩子：单条提交信息的首行格式与 Co-authored-by（--message-file）

CI 通过环境变量传参，避免把 PR 标题拼进 shell 命令：
    PR_TITLE、PR_BASE_SHA、PR_HEAD_SHA
本地可用参数：
    python scripts/check_pr_metadata.py --title "fix(deploy): 修复超时" --range origin/main..HEAD
    python scripts/check_pr_metadata.py --message-file .git/COMMIT_EDITMSG
push 到 main 时只有提交、没有标题，CI 只传 --range。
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
# git 自动生成的首行：合并、回退、autosquash，不要求符合标题格式
GENERATED_SUBJECT_RE = re.compile(r'^(Merge |Revert "|fixup! |squash! |amend! )')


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


def check_message(message: str) -> list[str]:
    """检查一条提交信息。git 编辑器里以 # 开头的注释行不属于提交信息。"""
    lines = [line for line in message.splitlines() if not line.startswith("#")]
    body = "\n".join(lines).strip()
    if not body:
        return []  # 空信息由 git 自己拒绝
    errors: list[str] = []
    subject = body.splitlines()[0]
    if not GENERATED_SUBJECT_RE.match(subject):
        errors += [e.replace("PR 标题", "提交信息首行") for e in check_title(subject)]
    if CO_AUTHOR_RE.search(body):
        errors.append("提交信息含 Co-authored-by，请删除该行")
    return errors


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
    parser.add_argument("--message-file", help="检查一条提交信息（commit-msg 钩子使用）")
    args = parser.parse_args()

    if args.title is None and args.rev_range is None and args.message_file is None:
        parser.error("需要 --title、--range 或 --message-file（或对应环境变量）")

    errors: list[str] = []
    if args.message_file is not None:
        with open(args.message_file, encoding="utf-8", errors="replace") as f:
            errors += check_message(f.read())
    if args.title is not None:
        errors += check_title(args.title)
    if args.rev_range is not None:
        errors += check_commits(args.rev_range)

    if errors:
        for error in errors:
            print(error)
        return 1
    if args.message_file is None:
        print("PR metadata check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
