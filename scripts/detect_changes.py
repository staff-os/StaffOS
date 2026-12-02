#!/usr/bin/env python3
"""质量门禁的改动范围识别：按「输出名 -> 路径正则」表判断每个 job 是否需要运行。

PR 比较合并提交与目标分支（HEAD^1..HEAD）；push、定时、手动触发一律全量运行。
门禁自身（本脚本、quality-gate.yml）改动时所有 job 都运行。新增组件只需在 COMPONENTS 里加一行。

镜像试构建耗时长，单独用 IMAGES 表按镜像判断，输出 images=<JSON 数组> 供 matrix 使用：
PR 只构建改动涉及的镜像；push 不构建（合并前已在 PR 上验证）；定时、手动触发构建全部镜像。

    python scripts/detect_changes.py --event pull_request --base HEAD^1 --head HEAD
结果按 name=true/false 逐行写入 $GITHUB_OUTPUT（未设置时打印到标准输出）。
"""

from __future__ import annotations

import argparse
import json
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

# 镜像名 -> 触发试构建的路径（Dockerfile、依赖清单、构建脚本、打进镜像的组件）。
# dataagent 依赖私有上游镜像，不在 CI 构建
_IMAGE_SHARED = r"|^scripts/ci_image_check\.sh$"
IMAGES: dict[str, str] = {
    "backend": (
        r"^services/backend/(Dockerfile|pyproject\.toml|uv\.lock|entrypoint\.sh)$"
        r"|^plugins/channel-(staffos|dingtalk)/" + _IMAGE_SHARED
    ),
    "llm-proxy": r"^services/llm-proxy/(Dockerfile|pyproject\.toml|uv\.lock)$" + _IMAGE_SHARED,
    "workbench": r"^services/workbench/(Dockerfile|package\.json|package-lock\.json|nginx[^/]*)$" + _IMAGE_SHARED,
    "qwenpaw": r"^artifacts/qwenpaw-image/|^bridges/qwenpaw/|^artifacts/(build|common)\.sh$" + _IMAGE_SHARED,
    "hermes": r"^artifacts/hermes-image/|^bridges/hermes/|^artifacts/(build|common)\.sh$" + _IMAGE_SHARED,
    "openclaw": (
        r"^artifacts/openclaw-image/|^artifacts/(build|common|verify)\.sh$" + _IMAGE_SHARED
    ),
}


def detect(files: list[str]) -> dict[str, bool]:
    if any(re.search(SHARED, f) for f in files):
        return dict.fromkeys(COMPONENTS, True)
    return {name: any(re.search(pattern, f) for f in files) for name, pattern in COMPONENTS.items()}


def detect_images(event: str, files: list[str]) -> list[str]:
    if event == "pull_request":
        return [name for name, pattern in IMAGES.items() if any(re.search(pattern, f) for f in files)]
    if event == "push":
        return []
    return list(IMAGES)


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
        files = []
        result = dict.fromkeys(COMPONENTS, True)

    lines = [f"{name}={'true' if run else 'false'}" for name, run in result.items()]
    lines.append(f"images={json.dumps(detect_images(args.event, files))}")
    print(" ".join(lines))
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
