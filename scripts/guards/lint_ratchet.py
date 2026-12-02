#!/usr/bin/env python3
"""外部 lint 工具的增量棘轮：只拦新增问题，存量不阻塞。

对比基线提交与目标提交中同一个文件的诊断，按「规则编号」计数；某个规则在目标版本里的次数
多于基线版本时，判定为新增并失败。按次数而不是按行号比较，改动挪动了行号不会误报。

支持的工具（CI 上预装或由 workflow 下载）：
    shellcheck   *.sh
    hadolint     Dockerfile、*.Dockerfile
    actionlint   .github/workflows/*.yml

用法：
    python scripts/guards/lint_ratchet.py --tool shellcheck --base-rev HEAD^1 --head-rev HEAD
    python scripts/guards/lint_ratchet.py --tool hadolint --all     # 全量报告，不失败（每周巡检）
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    code: str
    message: str


@dataclass(frozen=True)
class Tool:
    name: str
    pattern: re.Pattern[str]
    command: Callable[[str], list[str]]
    parse: Callable[[str, str], list[Finding]]


def _parse_shellcheck(output: str, path: str) -> list[Finding]:
    data = json.loads(output or '{"comments": []}')
    return [Finding(path, c["line"], f"SC{c['code']}", c["message"]) for c in data.get("comments", [])]


def _parse_hadolint(output: str, path: str) -> list[Finding]:
    return [Finding(path, c["line"], c["code"], c["message"]) for c in json.loads(output or "[]") or []]


def _parse_actionlint(output: str, path: str) -> list[Finding]:
    # actionlint 的 kind 是规则名（expression、syntax-check、shellcheck 等）；内嵌 shellcheck 时取 SC 编号细分
    findings = []
    for item in json.loads(output or "[]") or []:
        code = item["kind"]
        match = re.search(r"\b(SC\d+)\b", item["message"])
        if code == "shellcheck" and match:
            code = match.group(1)
        findings.append(Finding(path, item["line"], code, item["message"]))
    return findings


TOOLS = {
    "shellcheck": Tool(
        "shellcheck",
        re.compile(r"\.sh$"),
        lambda f: ["shellcheck", "--format=json1", f],
        _parse_shellcheck,
    ),
    "hadolint": Tool(
        "hadolint",
        re.compile(r"(^|/)Dockerfile[^/]*$|\.Dockerfile$"),
        lambda f: ["hadolint", "--format", "json", "--no-fail", f],
        _parse_hadolint,
    ),
    "actionlint": Tool(
        "actionlint",
        re.compile(r"^\.github/workflows/[^/]+\.ya?ml$"),
        lambda f: ["actionlint", "-format", "{{json .}}", f],
        _parse_actionlint,
    ),
}


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout.decode("utf-8", errors="replace")


def _file_at(rev: str | None, path: str) -> bytes | None:
    """读取某个提交里的文件内容；rev 为 None 表示工作区。文件不存在返回 None。"""
    if rev is None:
        p = Path(path)
        return p.read_bytes() if p.exists() else None
    result = subprocess.run(["git", "show", f"{rev}:{path}"], capture_output=True)
    return result.stdout if result.returncode == 0 else None


def lint_content(tool: Tool, path: str, content: bytes, runner: Callable[[list[str]], str]) -> list[Finding]:
    """把内容写进临时文件再检查，文件名保持原名，避免工具按文件名判断类型时出错。"""
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / Path(path).name
        target.write_bytes(content)
        return tool.parse(runner(tool.command(str(target))), path)


def new_findings(base: list[Finding], head: list[Finding]) -> list[Finding]:
    """按规则编号计数，目标版本多出来的次数视为新增，取该规则在目标版本中的全部位置供定位。"""
    base_count = Counter(f.code for f in base)
    head_count = Counter(f.code for f in head)
    grown = {code for code, n in head_count.items() if n > base_count.get(code, 0)}
    return [f for f in head if f.code in grown]


def _run(cmd: list[str]) -> str:
    # 这些工具发现问题时退出码非 0，结论以 JSON 输出为准
    return subprocess.run(cmd, capture_output=True).stdout.decode("utf-8", errors="replace")


def main(argv: list[str] | None = None, runner: Callable[[list[str]], str] = _run) -> int:
    parser = argparse.ArgumentParser(description="外部 lint 工具的增量棘轮")
    parser.add_argument("--tool", required=True, choices=sorted(TOOLS))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--base-rev", help="基线提交")
    mode.add_argument("--all", action="store_true", help="检查全部受跟踪文件，只报告不失败")
    parser.add_argument("--head-rev", help="目标提交（默认工作区）")
    args = parser.parse_args(argv)
    tool = TOOLS[args.tool]

    if args.all:
        files = [f for f in _git("ls-files").splitlines() if tool.pattern.search(f)]
        total = Counter()
        for path in files:
            content = _file_at(None, path)
            if content is None:
                continue
            for f in lint_content(tool, path, content, runner):
                total[f.code] += 1
        print(f"{tool.name}: {len(files)} 个文件，存量 {sum(total.values())} 条")
        for code, n in total.most_common():
            print(f"  {code}: {n}")
        return 0

    rev_range = [args.base_rev, args.head_rev] if args.head_rev else [args.base_rev]
    changed = _git("diff", "--name-only", "--diff-filter=ACMR", *rev_range).splitlines()
    files = [f for f in changed if tool.pattern.search(f)]
    added: list[Finding] = []
    for path in files:
        head = _file_at(args.head_rev, path)
        if head is None:
            continue
        base = _file_at(args.base_rev, path)
        base_findings = lint_content(tool, path, base, runner) if base is not None else []
        added += new_findings(base_findings, lint_content(tool, path, head, runner))

    if added:
        print(f"{tool.name}: 新增 {len(added)} 条问题（按规则计数多于基线，列出该规则的全部位置）：")
        for f in added:
            print(f"  {f.path}:{f.line}: {f.code} {f.message}")
        return 1
    print(f"{tool.name}: 检查 {len(files)} 个改动文件，无新增问题")
    return 0


if __name__ == "__main__":
    sys.exit(main())
