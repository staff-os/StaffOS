"""Pydantic schemas for 智能体分诊（triage）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# self: 通用助手自己做 / clarify: 先反问一句 / single: 单个员工可解决 /
# group: 需组队 / ask: 交回用户手选
#
# ``self`` 与 ``clarify`` 只在 dispatch 链路成立（``planner.decide`` 的两个开关）：
# 那边有一个真实的通用助手实例可以接活、也可以开口问。triage portal 那条链路的
# 落点只有「绑定单聊」与「建办公室」两种，不给它这两个取值。
TriageDecisionLiteral = Literal["self", "clarify", "single", "group", "ask"]

OBJECTIVE_MAX = 2000
# 自动组建群组的成员上限，与工作台保持一致。
GROUP_MEMBER_MAX = 6
GROUP_MEMBER_MIN = 2

# 澄清反问的硬上限。反复盘问比让用户在候选列表里点一次更烦 —— 到顶就不再给
# 模型这个选项，让它带着现有信息执行并说明按什么理解来做。
CLARIFY_MAX_ROUNDS = 2
# 反问的问题文本上限：一句具体的问题，不是一份问卷
QUESTION_MAX = 400


class TriageRequest(BaseModel):
    """用户提交的待解决问题。"""

    objective: str = Field(min_length=1, max_length=OBJECTIVE_MAX)


class CandidateOut(BaseModel):
    """一个候选 AI 员工。"""

    instance_id: str
    name: str
    description: str = ""
    summary: str = ""
    keywords: list[str] = Field(default_factory=list)
    cluster_id: str = ""
    online: bool = False
    score: float = 0.0


class LlmDecision(BaseModel):
    """LLM 返回的原始决策，字段全部宽松校验后再由 planner 做白名单过滤。"""

    decision: TriageDecisionLiteral
    agents: list[str] = Field(default_factory=list)
    coordinator: str | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    reason: str = ""
    group_name: str = ""
    # decision == "clarify" 时要问的那一句。空着等于没问出问题，planner 按降级走
    question: str = ""
    # 用户**自己开口**要求转手/组队（「找几个智能体」「组个群」「让专业的来」）。
    # 只在平台关掉「自动建群」时才要模型判这一项：那时 single/group 不再是平台
    # 可以自行选择的路，只有用户点名要转手才走得通，需要一个可判定的依据 ——
    # 光靠 prompt 里一句「除非用户要求」是约束不住模型的，planner 会据此复核。
    explicit_handoff: bool = False


class TriagePlan(BaseModel):
    """分诊结论 —— planner 的输出、executor 的输入。"""

    decision: TriageDecisionLiteral
    chosen_ids: list[str] = Field(default_factory=list)
    coordinator_id: str | None = None
    confidence: float = 0.0
    reason: str = ""
    group_name: str = ""
    # decision == "clarify" 时反问的问题，其余决策为空
    question: str = ""
    # False 表示本次决策未用上 LLM（降级为关键词序）
    llm_used: bool = False
    # 是否需要用户确认后才执行
    needs_confirm: bool = False


class TriageDecisionOut(BaseModel):
    """分诊决策的对外表示。"""

    id: str
    objective: str
    decision: TriageDecisionLiteral
    status: str
    chosen_ids: list[str] = Field(default_factory=list)
    coordinator_id: str | None = None
    confidence: float = 0.0
    reason: str = ""
    group_name: str = ""
    llm_used: bool = False
    needs_confirm: bool = False
    candidates: list[CandidateOut] = Field(default_factory=list)
    result_session_id: str | None = None
    result_workspace_id: str | None = None


class TriageConfirmRequest(BaseModel):
    """用户对分诊结论的处置。"""

    approved: bool
    # 用户改选的成员；留空则用决策原本的 chosen_ids
    agent_ids: list[str] = Field(default_factory=list)
    coordinator_id: str | None = Field(default=None, max_length=36)
    group_name: str = Field(default="", max_length=64)


class ProfileRefreshRequest(BaseModel):
    """批量回填能力画像。"""

    # 留空则回填组织内全部实例
    instance_ids: list[str] = Field(default_factory=list)
    # 忽略 source_hash 强制重算
    force: bool = False


class ProfileRefreshResult(BaseModel):
    refreshed: int
    skipped: int
    failed: int
