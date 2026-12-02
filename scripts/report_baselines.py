#!/usr/bin/env python3
"""基线趋势报告：统计各类存量基线与豁免注释的条目数，对比目标分支与本次改动。

基线只减不增。PR 中任何一项增加时失败并列出增量，除非 PR 带 `baseline-increase` 标签
（由维护者在 PR 描述「新增的豁免」里说明理由后添加）。push 与定时触发只报告，不失败。

    python scripts/report_baselines.py --base-rev origin/main --head-rev HEAD
    python scripts/report_baselines.py --head-rev HEAD                 # 只统计当前值
结果同时写入 $GITHUB_STEP_SUMMARY（若设置）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass

ALLOW_LABEL = "baseline-increase"


def _git(*args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], capture_output=True)


def read_file(rev: str, path: str) -> str | None:
    result = _git("show", f"{rev}:{path}")
    return result.stdout.decode("utf-8", errors="replace") if result.returncode == 0 else None


def count_pattern(rev: str, pattern: str, pathspecs: list[str]) -> int:
    """git grep 统计某个提交里匹配的行数（-E 扩展正则）。"""
    result = _git("grep", "-c", "-E", pattern, rev, "--", *pathspecs)
    if result.returncode not in (0, 1):
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace"))
    return sum(int(line.rsplit(":", 1)[1]) for line in result.stdout.decode("utf-8", errors="replace").splitlines())


def count_ignore_imports(text: str | None) -> int:
    if text is None:
        return 0
    contracts = tomllib.loads(text).get("tool", {}).get("importlinter", {}).get("contracts", [])
    return sum(len(c.get("ignore_imports", [])) for c in contracts)


def count_eslint_suppressions(text: str | None) -> int:
    if text is None:
        return 0
    return sum(rule["count"] for rules in json.loads(text).values() for rule in rules.values())


def count_lines(text: str | None) -> int:
    if text is None:
        return 0
    return sum(1 for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#"))


@dataclass(frozen=True)
class Baseline:
    name: str
    location: str
    measure: Callable[[str], int]


BASELINES = (
    Baseline(
        "导入边界存量违规",
        "services/backend/pyproject.toml 的 ignore_imports",
        lambda rev: count_ignore_imports(read_file(rev, "services/backend/pyproject.toml")),
    ),
    Baseline(
        "工作台 lint 存量",
        "services/workbench/eslint-suppressions.json",
        lambda rev: count_eslint_suppressions(read_file(rev, "services/workbench/eslint-suppressions.json")),
    ),
    Baseline(
        "模型与迁移的历史漂移",
        "services/backend/alembic/drift_baseline.txt",
        lambda rev: count_lines(read_file(rev, "services/backend/alembic/drift_baseline.txt")),
    ),
    Baseline(
        "守卫豁免",
        "*.py 中的 guard-ignore: 注释",
        lambda rev: count_pattern(rev, r"#\s*guard-ignore:", ["*.py", ":!scripts/guards/"]),
    ),
    Baseline(
        "Ruff 豁免",
        "*.py 中的 # noqa 注释",
        lambda rev: count_pattern(rev, r"#\s*noqa", ["*.py", ":!scripts/"]),
    ),
    Baseline(
        "ESLint 豁免",
        "*.ts / *.tsx 中的 eslint-disable 注释",
        lambda rev: count_pattern(rev, r"eslint-disable", ["*.ts", "*.tsx", "*.mts", ":!**/dist/**"]),
    ),
)


def compare(base: dict[str, int] | None, head: dict[str, int]) -> list[str]:
    """返回增加了的基线名称。"""
    if base is None:
        return []
    return [name for name, value in head.items() if value > base[name]]


def render(base: dict[str, int] | None, head: dict[str, int]) -> str:
    lines = ["## 基线趋势", "", "| 基线 | 位置 | 目标分支 | 本次 | 变化 |", "|------|------|---------:|-----:|-----:|"]
    for b in BASELINES:
        now = head[b.name]
        if base is None:
            lines.append(f"| {b.name} | {b.location} | - | {now} | - |")
            continue
        delta = now - base[b.name]
        mark = f"+{delta} 增加" if delta > 0 else (f"{delta}" if delta < 0 else "0")
        lines.append(f"| {b.name} | {b.location} | {base[b.name]} | {now} | {mark} |")
    return "\n".join(lines) + "\n"


def measure(rev: str) -> dict[str, int]:
    return {b.name: b.measure(rev) for b in BASELINES}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="基线趋势报告")
    parser.add_argument("--base-rev", help="对比基线（目标分支）；省略时只统计当前值")
    parser.add_argument("--head-rev", default="HEAD")
    parser.add_argument("--report-only", action="store_true", help="只报告，增加时也不失败（push、定时触发）")
    parser.add_argument(
        "--labels", default=os.environ.get("PR_LABELS", ""), help="PR 标签，逗号分隔；含 baseline-increase 时放行"
    )
    args = parser.parse_args(argv)

    head = measure(args.head_rev)
    base = measure(args.base_rev) if args.base_rev else None
    report = render(base, head)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(report)

    grown = compare(base, head)
    if not grown or args.report_only:
        return 0
    labels = {label.strip() for label in re.split(r"[,\n]", args.labels) if label.strip()}
    if ALLOW_LABEL in labels:
        print(f"基线增加（{'、'.join(grown)}），PR 带有 {ALLOW_LABEL} 标签，放行")
        return 0
    print(
        f"基线增加：{'、'.join(grown)}。基线只减不增；确需增加时在 PR 描述「新增的豁免」里逐条说明理由，"
        f"由维护者添加 {ALLOW_LABEL} 标签后重新运行本 job"
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
