#!/usr/bin/env python3
"""对比两份 mypy JSON 输出（mypy -O json），报告本次新增 / 修复的类型诊断。

行号会随改动漂移，因此按「文件 + 错误码 + 消息」计数比较，目标版本多出来的才算新增。
默认只出报告、不阻塞（退出码 0）；传 --fail-on-new <路径前缀> 后，该前缀下出现新增诊断时退出码为 1，
用于日后对核心目录（如 app/services/）改为阻塞。

用法：
    python scripts/type_diff.py --base base.jsonl --head head.jsonl [--output report.md] [--fail-on-new app/services/]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

MARKER = "<!-- type-diff-report -->"
MAX_LISTED = 50


@dataclass(frozen=True)
class Diagnostic:
    file: str
    line: int
    code: str
    message: str

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.file, self.code, self.message)


def load(path: Path) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    if not path.exists():
        return diagnostics
    for raw in path.read_text(encoding="utf-8").splitlines():
        raw = raw.strip().lstrip("﻿")
        if not raw.startswith("{"):
            continue
        item = json.loads(raw)
        if item.get("severity") != "error":
            continue
        diagnostics.append(
            Diagnostic(
                file=str(item.get("file", "")).replace("\\", "/"),
                line=int(item.get("line") or 0),
                code=str(item.get("code") or "misc"),
                message=str(item.get("message", "")),
            )
        )
    return diagnostics


def excess(minuend: list[Diagnostic], subtrahend: list[Diagnostic]) -> list[Diagnostic]:
    """minuend 中按 key 计数多于 subtrahend 的那些条目。"""
    counts = Counter(d.key for d in subtrahend)
    grouped: dict[tuple[str, str, str], list[Diagnostic]] = defaultdict(list)
    for d in minuend:
        grouped[d.key].append(d)
    result: list[Diagnostic] = []
    for key, items in grouped.items():
        extra = len(items) - counts.get(key, 0)
        if extra > 0:
            result.extend(sorted(items, key=lambda d: d.line)[-extra:])
    return sorted(result, key=lambda d: (d.file, d.line, d.code))


def render(base: list[Diagnostic], head: list[Diagnostic], new: list[Diagnostic], fixed: list[Diagnostic]) -> str:
    lines = [
        MARKER,
        "### 类型检查报告（mypy，仅提示不阻塞）",
        "",
        f"目标分支 {len(base)} 条 → 本 PR {len(head)} 条：新增 **{len(new)}**，修复 **{len(fixed)}**。",
    ]
    if new:
        lines += ["", "<details open><summary>新增的诊断</summary>", "", "| 位置 | 错误码 | 消息 |", "|---|---|---|"]
        for d in new[:MAX_LISTED]:
            message = d.message.replace("|", "\\|")
            lines.append(f"| `{d.file}:{d.line}` | `{d.code}` | {message} |")
        if len(new) > MAX_LISTED:
            lines.append(f"| … | | 另有 {len(new) - MAX_LISTED} 条未列出 |")
        lines += ["", "</details>"]
    if fixed:
        by_code = Counter(d.code for d in fixed)
        summary = "、".join(f"`{code}` × {n}" for code, n in by_code.most_common())
        lines += ["", f"修复的诊断：{summary}"]
    if not new and not fixed:
        lines += ["", "本 PR 没有引入或修复类型诊断。"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", type=Path, required=True, help="目标分支的 mypy -O json 输出")
    parser.add_argument("--head", type=Path, required=True, help="本 PR 的 mypy -O json 输出")
    parser.add_argument("--output", type=Path, help="Markdown 报告写到该文件；默认打印到标准输出")
    parser.add_argument("--fail-on-new", action="append", default=[], metavar="PREFIX",
                        help="该路径前缀下出现新增诊断时退出码为 1，可重复")
    args = parser.parse_args(argv)

    base, head = load(args.base), load(args.head)
    new, fixed = excess(head, base), excess(base, head)
    report = render(base, head, new, fixed)
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    else:
        sys.stdout.write(report)

    blocking = [d for d in new if any(d.file.startswith(p) for p in args.fail_on_new)]
    if blocking:
        print(f"{len(blocking)} 条新增诊断位于阻塞目录 {', '.join(args.fail_on_new)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
