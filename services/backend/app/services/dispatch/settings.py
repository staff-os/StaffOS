"""调度行为的平台级开关。

两项，都默认**关闭**：

- **分诊编排**（``dispatch_triage_enabled``）：统一工作入口收到一句话之后，要不要
  先召回候选、让 planner 决定交给谁。关掉之后不再做这轮判断，用户的话直接交给通用
  助手对话执行 —— 少一层不稳定的中间判断，回复更快也更可预期。要恢复「平台先分诊
  再决定派给谁」，在管理端「AI 员工 → 协作调度」里打开。
- **自动建群**（``dispatch_auto_group_enabled``）：通用助手要不要自动拉智能体建群组。
  拉群对用户是有成本的 —— 多一个群、多几位在场的员工、多一轮等待，而相当一部分任务
  通用助手自己就能做完。关掉之后只在用户自己开口要求转手/组队时才建群（见
  ``triage/planner.py`` 的 ``auto_group`` 参数）。

开关是**系统级**的（``system_configs`` 表），不按用户、不按会话 —— 它决定的是这
个平台的协作形态，不是某一次对话的临时选项。
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import config_service

logger = logging.getLogger(__name__)

# system_configs 里的键名。值是字符串 "true" / "false"。
AUTO_GROUP_KEY = "dispatch_auto_group_enabled"
TRIAGE_KEY = "dispatch_triage_enabled"

# 键不存在（从没配过）时的取值。两项**都默认关**，见模块 docstring。
AUTO_GROUP_DEFAULT = False
TRIAGE_DEFAULT = False


def parse_bool(raw: str | None, default: bool) -> bool:
    """把配置里的原始字符串解读成布尔。无值/无法识别一律回落到默认值。

    只认 "true"/"false" 那一对（前端写进去的就是它们）。别的值当成没配过，
    而不是当成 True —— 一个拼错的配置项不该悄悄打开有副作用的行为。
    """
    if raw is None:
        return default
    token = raw.strip().lower()
    if token in {"true", "1", "yes", "on"}:
        return True
    if token in {"false", "0", "no", "off"}:
        return False
    return default


def parse_auto_group(raw: str | None) -> bool:
    """``parse_bool`` 在自动建群开关上的具名版本（既有调用方与测试仍在用）。"""
    return parse_bool(raw, AUTO_GROUP_DEFAULT)


async def _flag(db: AsyncSession, key: str, default: bool) -> bool:
    """读一个系统级布尔开关。读失败不抛，按默认值走。

    调度是提效功能，不该因为读不到一个开关（数据库抖动之类）就把用户的这句话
    挡回去。两个开关的默认值都会落到「通用助手自己做」，那是本来就有的一等分支。
    """
    try:
        raw = await config_service.get_config(key, db)
    except Exception:
        logger.warning(
            "dispatch.settings: 读取 %s 失败，按默认值 %s 走", key, default,
            exc_info=True,
        )
        return default
    return parse_bool(raw, default)


async def auto_group_enabled(db: AsyncSession) -> bool:
    """这个平台是否允许通用助手**自动**拉智能体建群组。"""
    return await _flag(db, AUTO_GROUP_KEY, AUTO_GROUP_DEFAULT)


async def triage_enabled(db: AsyncSession) -> bool:
    """统一工作入口是否先分诊再决定交给谁。

    关着（默认）时不召回候选、不跑 planner，用户的话直接交给通用助手执行，等价于
    「和通用助手直接对话」。
    """
    return await _flag(db, TRIAGE_KEY, TRIAGE_DEFAULT)
