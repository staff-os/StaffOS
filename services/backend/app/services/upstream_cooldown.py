"""上游依赖的失败冷却 — 让确定性失败在冷却期内立刻降级，而不是每次都干等一遍超时。

平台内部推理与 embedding 都是「增强项」：调不通就降级（标题退回截断首问、分诊退回
关键词匹配），主流程照走。但降级的**代价**一直是隐形的 —— 上游挂着时每一次调用仍会
完整付出一遍连接 / 超时的等待，而调用点常常在循环里。

踩过的现场：一次分诊里 ``ensure_profiles`` 给 4 个 AI 员工补画像，默认模型每次都
返回 ``content: null``（各 ~11s），embedding 端点每次都 404，用户对着「思考中」等了
将近一分钟，最后拿到的还是纯关键词匹配的结果 —— 那一分钟里没有任何一次尝试有过
成功的可能，第一次失败就已经把答案告诉我们了。

所以：**同一个上游连着失败，就在冷却期内直接跳过**。冷却期一过自动放行下一次
（half-open：那一次成不成由它自己决定），成功即清零。状态只在进程内存里，重启即忘 ——
它是短命的运行时状态，不值得落库，多副本各自冷却也不影响正确性。

冷却不改变任何调用方的失败语义：被冷却拦下时抛 / 返回的东西与真去调一遍失败时完全
一致，只是快了几十秒。
"""

from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)

# 默认冷却时长。取值权衡：要盖得住一次请求内的连环调用（补一批画像、检索多个知识库），
# 又要短到「管理端刚把配置改对」的人不会觉得改了没用 —— 最多等一个冷却期。
DEFAULT_COOLDOWN_S = 30.0


class Cooldown:
    """一个上游依赖的失败冷却器，按 ``key`` 分别计。

    ``key`` 应当标识「同一个会一起好、一起坏的东西」：embedding 用端点 + 模型，
    内部推理用 provider + 模型。粒度太粗会让一个模型挂掉牵连其余，太细则冷却永远
    命不中。
    """

    __slots__ = ("_name", "_cooldown_s", "_until", "_reason")

    def __init__(self, name: str, cooldown_s: float = DEFAULT_COOLDOWN_S):
        self._name = name
        self._cooldown_s = cooldown_s
        self._until: dict[str, float] = {}
        self._reason: dict[str, str] = {}

    def blocked(self, key: str) -> str | None:
        """还在冷却期内则返回上次的失败原因，否则返回 None（可以去试）。

        到期即放行且不清状态：那一次就是 half-open 探测，它自己的结果会通过
        :meth:`fail` / :meth:`ok` 决定下一步。
        """
        until = self._until.get(key)
        if until is None:
            return None
        if time.monotonic() >= until:
            return None
        return self._reason.get(key) or "上游最近失败"

    def fail(self, key: str, reason: str) -> None:
        """记一次失败并开始（或续上）冷却。"""
        self._until[key] = time.monotonic() + self._cooldown_s
        self._reason[key] = reason
        logger.info(
            "%s: %s 进入 %.0fs 冷却，期间直接降级：%s",
            self._name, key, self._cooldown_s, reason,
        )

    def ok(self, key: str) -> None:
        """记一次成功，立即解除冷却。"""
        if self._until.pop(key, None) is not None:
            self._reason.pop(key, None)
            logger.info("%s: %s 已恢复，解除冷却", self._name, key)

    def reset(self) -> None:
        """清空全部冷却状态。给测试和「配置刚改完，别等了」用。"""
        self._until.clear()
        self._reason.clear()
