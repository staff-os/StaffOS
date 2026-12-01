#!/usr/bin/env python3
"""拉取内置 embedding 模型的权重（bge-small-zh-v1.5 int8 ONNX）。

权重不进版本库 —— 23MB 二进制会一直躺在 git 历史里，换一次模型多一份。改为构建时
从 ModelScope 拉，按 sha256 校验。

**校验不是可选项**：上游仓库是第三方转换的（`Maiteka/bge-small-zh-v1.5-onnx`，不是
BAAI 官方账号），sha256 锁死的是「我们实测过语义质量的那一份文件」。上游内容一改，
构建就该失败，而不是把一份没人看过的二进制悄悄装进镜像。

用法：

    python scripts/fetch_embedding_model.py           # 拉取（已存在且校验通过则跳过）
    python scripts/fetch_embedding_model.py --check   # 只校验，不下载
    python scripts/fetch_embedding_model.py --force   # 重新下载

Docker 构建期会调它。**失败不阻断部署**：拉不到权重时内置 embedding 会自动降级到哈希
袋（词面匹配），检索能力下降但服务照常起 —— 所以离线构建环境可以直接跳过这一步，用
`--allow-offline` 让它以 0 退出。
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import urllib.request
from pathlib import Path

REPO = "Maiteka/bge-small-zh-v1.5-onnx"
BASE_URL = f"https://modelscope.cn/models/{REPO}/resolve/master"

# 与 app/services/knowledge/onnx_embedding.py 的 EXPECTED_SHA256 保持一致。
# 那边是运行时的真相，这边是下载时的闸门，两处必须同值 —— test_onnx_embedding.py
# 里有一条测试专门盯着这件事。
FILES = {
    "model_qint8.onnx": "bcb1f7d6cf43a0ddf3775439da04d4eef5f0e60dcb05796ff1218e9ab9dc23c4",
    "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",  # gitleaks:allow 模型文件 SHA-256 校验值
}

DEFAULT_TARGET_DIR = (
    Path(__file__).resolve().parents[1]
    / "services" / "backend" / "app" / "data" / "embedding" / "bge-small-zh-v1.5"
)
"""仓库布局下的默认落点。容器里 /app 就是 backend 根目录、没有 services/backend
这一层，所以 Dockerfile 会显式传 --target-dir。"""

_TIMEOUT_S = 180


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check(target_dir: Path) -> list[str]:
    """返回问题清单，空表示齐全且校验通过。"""
    problems = []
    for name, expected in FILES.items():
        path = target_dir / name
        if not path.exists():
            problems.append(f"{name}: 缺失")
        elif (actual := sha256_of(path)) != expected:
            problems.append(f"{name}: sha256 不匹配（期望 {expected[:12]}…，实际 {actual[:12]}…）")
    return problems


def download(name: str, expected: str, target_dir: Path) -> None:
    """下载单个文件并校验；校验失败会删掉半成品再抛，避免留下一份坏权重。"""
    url = f"{BASE_URL}/{name}"
    target = target_dir / name
    tmp = target.with_suffix(target.suffix + ".part")

    print(f"  下载 {name} … ", end="", flush=True)
    with urllib.request.urlopen(url, timeout=_TIMEOUT_S) as resp, tmp.open("wb") as out:
        while chunk := resp.read(1 << 20):
            out.write(chunk)

    actual = sha256_of(tmp)
    if actual != expected:
        tmp.unlink(missing_ok=True)
        raise SystemExit(
            f"\nsha256 不匹配：{name}\n"
            f"  期望 {expected}\n  实际 {actual}\n"
            f"上游文件可能已变更。人工核对 {BASE_URL}/{name} 的内容，"
            f"确认无误后同步更新本脚本与 onnx_embedding.EXPECTED_SHA256。"
        )
    size = tmp.stat().st_size
    tmp.replace(target)
    print(f"{size:,} 字节 ✓")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只校验已有文件，不下载")
    parser.add_argument("--force", action="store_true", help="忽略已有文件，重新下载")
    parser.add_argument(
        "--target-dir", type=Path, default=DEFAULT_TARGET_DIR,
        help="权重落点。容器内与仓库的目录层级不同，Dockerfile 会显式传这个",
    )
    parser.add_argument(
        "--allow-offline", action="store_true",
        help="下载失败时以 0 退出（内置 embedding 会降级到哈希袋，服务仍可用）",
    )
    args = parser.parse_args()
    target_dir: Path = args.target_dir

    if args.check:
        problems = check(target_dir)
        if problems:
            print("权重有问题：")
            for p in problems:
                print(f"  - {p}")
            return 1
        print(f"权重齐全且校验通过：{target_dir}")
        return 0

    if not args.force and not check(target_dir):
        print(f"权重已就位，跳过下载：{target_dir}")
        return 0

    target_dir.mkdir(parents=True, exist_ok=True)
    print(f"从 ModelScope 拉取 {REPO} → {target_dir}")
    try:
        for name, expected in FILES.items():
            path = target_dir / name
            if not args.force and path.exists() and sha256_of(path) == expected:
                print(f"  {name} 已就位，跳过")
                continue
            download(name, expected, target_dir)
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 — 网络问题不该让构建炸掉
        print(f"\n下载失败：{exc}", file=sys.stderr)
        if args.allow_offline:
            print(
                "已按 --allow-offline 放行：内置 embedding 将降级到哈希袋（词面匹配）。",
                file=sys.stderr,
            )
            return 0
        return 1

    print("完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
