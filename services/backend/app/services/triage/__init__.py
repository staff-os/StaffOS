"""智能体分诊 — 把「用户要解决的问题」映射到「由哪个/哪些 AI 员工来做」。

- ``capability_profile``：维护每个 AI 员工的能力画像（自述 + 关键词 + 向量）
- ``matcher``：按目标召回候选员工
- ``planner``：决定单聊 / 组队 / 交回用户手选
- ``executor``：落地为工作台会话或新建工作区
"""

import hashlib


def objective_hash(objective: str) -> str:
    """``TriageDecision.objective_hash`` 的唯一算法。

    幂等复用按它查，分诊与全局调度两条链路都会写这个字段 —— 算法必须只有一处，
    否则同一个目标在两边算出不同 hash，复用直接失效。
    """
    return hashlib.sha256(objective.strip().encode("utf-8")).hexdigest()
