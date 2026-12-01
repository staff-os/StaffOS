"""沙箱目录快照 diff——识别一轮 agent 回复中新生成的文件。

工具级检测（写文件工具入参）只覆盖 openclaw agent-event 链路；qwenpaw/hermes
链路没有工具级检测，且 shell 命令（python-docx、pandoc …）生成的文件任何链路
都感知不到。兜底方案：回复前后对沙箱目录做快照 diff，把本轮新增/变更的文件
登记为产物。工作台单聊（run 产物）与群聊（消息附件）共用本模块。
"""

import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

SNAPSHOT_MAX_DEPTH = 4  # 目录递归深度上限
SNAPSHOT_MAX_DIRS = 30  # 目录扫描次数上限（PodFS 每层一次 kubectl exec）
SNAPSHOT_MAX_FILES = 500  # 快照文件条目上限
SNAPSHOT_MAX_ARTIFACTS = 20  # 单轮登记产物数上限
# 依赖/缓存目录不进快照：agent 装依赖（npm install 等）会往目录塞成百上千
# 个包文件，它们不是对话交付物（隐藏目录已按点前缀过滤）。
SNAPSHOT_SKIP_DIRS = frozenset({"node_modules", "__pycache__", "venv", "site-packages"})


async def snapshot_sandbox_files(
    instance: Any,
    db: AsyncSession,
    root_rel: str,
    *,
    max_depth: int = SNAPSHOT_MAX_DEPTH,
    skip_dir: Callable[[str], bool] | None = None,
) -> dict[str, tuple[float, int]] | None:
    """递归快照沙箱目录，返回 ``{rel_path: (mtime, size)}``。

    目录不存在返回空 dict（首轮对话尚未建目录）；扫描失败返回 None，调用方
    据此跳过 diff——快照只是产物登记的兜底，任何失败都不影响回复主流程。
    跳过隐藏文件/目录（agent 的缓存与运行时状态目录）。

    *max_depth* / *skip_dir* 供 workspace 根的兜底浅扫使用：那里要压平深度、
    并跳过群组目录与其他会话目录（见 dispatch/orchestrator 的根目录兜底）。
    """
    from app.services.nfs_mount import remote_fs

    if instance is None:
        return None
    files: dict[str, tuple[float, int]] = {}
    try:
        async with remote_fs(instance, db) as fs:
            stack: list[tuple[str, int]] = [(root_rel, 0)]
            dirs_scanned = 0
            while stack and dirs_scanned < SNAPSHOT_MAX_DIRS:
                dir_rel, depth = stack.pop()
                dirs_scanned += 1
                items = await fs.list_dir(dir_rel)
                if items is None:
                    continue
                for item in items:
                    name = str(item.get("name") or "")
                    if not name or name.startswith("."):
                        continue
                    child = f"{dir_rel}/{name}"
                    if item.get("is_dir"):
                        if (
                            name not in SNAPSHOT_SKIP_DIRS
                            and depth + 1 < max_depth
                            and not (skip_dir and skip_dir(name))
                        ):
                            stack.append((child, depth + 1))
                        continue
                    files[child] = (
                        float(item.get("modified_at") or 0),
                        int(item.get("size") or 0),
                    )
                    if len(files) >= SNAPSHOT_MAX_FILES:
                        return files
    except Exception as e:
        logger.warning("sandbox file snapshot failed (root=%s): %s", root_rel, e)
        return None
    return files


async def probe_sandbox_file(
    instance: Any, db: AsyncSession, rel_path: str,
) -> tuple[str, int | None]:
    """探测沙箱里的单个文件，返回 ``(status, size)``。

    status 取值：``found``（存在，size 为字节数）、``missing``（确认不存在）、
    ``unknown``（连不上实例或探测出错）。调用方只应在 ``missing`` 时跳过产物
    登记——探测失败时宁可多登记一个产物，也不吞掉真实交付物。
    """
    from app.services.nfs_mount import remote_fs

    if instance is None:
        return "unknown", None
    try:
        async with remote_fs(instance, db) as fs:
            stat = await fs.file_stat(rel_path)
    except Exception as e:
        logger.warning("sandbox file probe failed (path=%s): %s", rel_path, e)
        return "unknown", None
    if stat is None:
        return "missing", None
    size = stat.get("size")
    return "found", size if isinstance(size, int) else None


def diff_snapshot(
    pre: dict[str, tuple[float, int]],
    post: dict[str, tuple[float, int]],
) -> list[tuple[str, int, float]]:
    """返回 post 相比 pre 新增或内容变化的文件 ``[(rel_path, size, mtime)]``，按路径排序。"""
    return sorted(
        (path, meta[1], meta[0]) for path, meta in post.items() if pre.get(path) != meta
    )


def merge_artifact_candidates(
    changed: list[tuple[str, int, float]],
    buffered: dict[str, int | None],
    snapshot: dict[str, tuple[float, int]] | None,
    fallback_mtime: float,
) -> list[tuple[str, int, float]]:
    """把工具级检测缓冲的候选并入快照 diff 结果，返回统一的候选列表。

    *buffered* 是本轮写文件工具报告过的 ``{rel_path: size}``（size 可能未知）。
    快照里有的条目以快照元数据为准；快照没有的（写到会话目录之外、或快照
    扫描失败）用 *fallback_mtime* 补时间戳——它们都是本轮刚写的，排在最新。
    """
    merged = {path: (path, size, mtime) for path, size, mtime in changed}
    for path, size in buffered.items():
        if path in merged:
            continue
        meta = (snapshot or {}).get(path)
        if meta is not None:
            merged[path] = (path, meta[1], meta[0])
        else:
            merged[path] = (path, size or 0, fallback_mtime)
    return sorted(merged.values())


def select_delivered_artifacts(
    changed: list[tuple[str, int, float]],
    reply_text: str,
    limit: int = SNAPSHOT_MAX_ARTIFACTS,
) -> list[tuple[str, int]]:
    """从候选文件中挑出值得作为产物展示的交付物 ``[(rel_path, size)]``。

    候选来自快照 diff，以及工具级检测缓冲后并进来的条目（见
    ``merge_artifact_candidates``）。

    agent 干活时会产生用户不关心的中间文件（生成脚本、解包的依赖等）。
    回复正文里提到的文件名是"用户关心的交付物"最准的信号——命中时只登记
    这些文件；一个都没提到时按修改时间降序兜底（最后生成的最可能是交付物），
    再按 limit 截断。
    """
    mentioned = [
        (path, size, mtime)
        for path, size, mtime in changed
        if path.rsplit("/", 1)[-1] in reply_text
    ]
    pool = mentioned if mentioned else changed
    pool = sorted(pool, key=lambda c: c[2], reverse=True)[:limit]
    return [(path, size) for path, size, _ in pool]
