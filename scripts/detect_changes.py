#!/usr/bin/env python3
"""质量门禁的改动范围识别：按「输出名 -> 路径正则」表判断每个 job 是否需要运行。

PR 比较合并提交与目标分支（HEAD^1..HEAD）；push、定时、手动触发一律全量运行。
门禁自身（本脚本、quality-gate.yml）改动时所有 job 都运行。新增组件只需在 COMPONENTS 里加一行。

    python scripts/detect_changes.py --event pull_request --base HEAD^1 --head HEAD
结果按 name=true/false 逐行写入 $GITHUB_OUTPUT（未设置时打印到标准输出）。
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

COMPONENTS: dict[str, str] = {
    "backend": r"^services/backend/",
    "workbench": r"^services/workbench/",
    "llm_proxy": r"^services/llm-proxy/",
    # dataagent 是否保留尚未确定，暂不接入（见 docs/代码质量保障方案.md 第 9 节）
    "bridges": r"^bridges/(hermes|qwenpaw)/",
    "plugins": r"^plugins/",
    "infra": (
        r"\.sh$|(^|/)Dockerfile[^/]*$|\.Dockerfile$|^\.github/workflows/|^deploy/k8s/"
        r"|^docker-compose\.yml$|^scripts/guards/lint_ratchet\.py$"
    ),
}
SHARED = r"^\.github/workflows/quality-gate\.yml$|^scripts/detect_changes\.py$"


def detect(files: list[str]) -> dict[str, bool]:
    if any(re.search(SHARED, f) for f in files):
        return dict.fromkeys(COMPONENTS, True)
    return {name: any(re.search(pattern, f) for f in files) for name, pattern in COMPONENTS.items()}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--event", required=True)
    parser.add_argument("--base", default="HEAD^1")
    parser.add_argument("--head", default="HEAD")
    args = parser.parse_args()

    if args.event == "pull_request":
        out = subprocess.run(
            ["git", "diff", "--name-only", args.base, args.head], check=True, capture_output=True, text=True
        ).stdout
        files = out.splitlines()
        print("\n".join(files))
        result = detect(files)
    else:
        result = dict.fromkeys(COMPONENTS, True)

    lines = [f"{name}={'true' if run else 'false'}" for name, run in result.items()]
    print(" ".join(lines))
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
