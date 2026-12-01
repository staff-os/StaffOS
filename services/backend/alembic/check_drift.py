"""模型与迁移的漂移检查（只减不增的基线）。

库升级到 head 后，用 autogenerate 的比较逻辑对照 ORM 模型与真实库结构：
- 出现基线之外的差异 → 失败：模型改了却没有生成迁移（或迁移与模型不一致）
- 基线里的条目已不再出现 → 失败：历史漂移已修复，请把该行从基线删掉，基线只能变短

基线收录的是已知的历史漂移，例如 CE 不加载的 EE 表、裸 SQL 建的 trgm 索引，
它们也是 autogenerate 每次都要手工剔除的假阳性。

用法（services/backend 目录下，DATABASE_URL 指向已 upgrade head 的库）：
    uv run python alembic/check_drift.py
    uv run python alembic/check_drift.py --write-baseline   # 仅在清理历史漂移后使用
"""

import argparse
import asyncio
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from alembic.autogenerate import compare_metadata  # noqa: E402
from alembic.migration import MigrationContext  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.models import Base  # noqa: E402 — 导入即注册全部模型

BASELINE_PATH = Path(__file__).with_name("drift_baseline.txt")


def _describe(diff: tuple) -> str:
    """把 autogenerate 的差异元组转成稳定、可读的一行文本。"""
    op = diff[0]
    if op in ("add_table", "remove_table"):
        return f"{op} {diff[1].name}"
    if op in ("add_column", "remove_column"):
        return f"{op} {diff[2]}.{diff[3].name}"
    if op in ("add_index", "remove_index"):
        index = diff[1]
        return f"{op} {index.table.name}.{index.name}"
    if op in ("add_constraint", "remove_constraint"):
        constraint = diff[1]
        return f"{op} {constraint.table.name}.{constraint.name or type(constraint).__name__}"
    if op in ("add_fk", "remove_fk"):
        fk = diff[1]
        cols = ",".join(c.name for c in fk.columns)
        return f"{op} {fk.table.name}({cols}) -> {fk.referred_table.name}"
    if op.startswith("modify_"):
        _, _schema, table, column, _kw, old, new = diff
        return f"{op} {table}.{column}: {old!r} -> {new!r}"
    return repr(diff)


def _flatten(diffs: list) -> set[str]:
    lines: set[str] = set()
    for diff in diffs:
        # 同一列的多项 modify_* 会被归成一个列表
        for item in diff if isinstance(diff, list) else [diff]:
            lines.add(_describe(item))
    return lines


async def current_drift() -> set[str]:
    engine = create_async_engine(settings.DATABASE_URL, connect_args={"ssl": False})
    try:
        async with engine.connect() as conn:
            diffs = await conn.run_sync(
                lambda sync_conn: compare_metadata(
                    MigrationContext.configure(sync_conn, opts={"compare_type": True}),
                    Base.metadata,
                )
            )
    finally:
        await engine.dispose()
    return _flatten(diffs)


def load_baseline() -> set[str]:
    if not BASELINE_PATH.exists():
        return set()
    return {
        line.strip()
        for line in BASELINE_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }


def write_baseline(lines: set[str]) -> None:
    header = (
        "# 已知的模型/迁移历史漂移，由 alembic/check_drift.py 维护。\n"
        "# 只允许删除（修复漂移后删掉对应行），不要为新改动追加条目：新改动应生成迁移。\n"
    )
    BASELINE_PATH.write_text(header + "".join(f"{line}\n" for line in sorted(lines)), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write-baseline", action="store_true", help="用当前差异覆盖基线")
    args = parser.parse_args()

    current = asyncio.run(current_drift())
    if args.write_baseline:
        write_baseline(current)
        print(f"baseline written: {len(current)} entries -> {BASELINE_PATH.name}")
        return 0

    baseline = load_baseline()
    new = sorted(current - baseline)
    stale = sorted(baseline - current)
    if new:
        print("检测到基线之外的模型/迁移差异（模型改了但没有生成迁移？）：")
        for line in new:
            print(f"  + {line}")
        print("请运行 uv run alembic revision --autogenerate -m \"<english_summary>\" 生成迁移。")
    if stale:
        print(f"以下历史漂移已不存在，请从 {BASELINE_PATH.name} 删除对应行（基线只减不增）：")
        for line in stale:
            print(f"  - {line}")
    if new or stale:
        return 1
    print(f"migration drift check passed ({len(baseline)} known baseline entries)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
