"""Hint 状态机（V0.6.4）：根据当前教学状态与学生回答，确定性地推进提示等级。

它是**纯函数式**的：输入"当前状态 + 这一次的评估结果"，输出"下一决策 + 下一状态
+ 新的计数器"，不读写数据库、不碰网络、不构建 Prompt。所以它可以被穷举测试——
V0.6.4 的验收要求正是"用纯单元测试完整覆盖状态转移，不调用真实 Qwen"。

固定升级链（spec 原文）
-----------------------

```text
新题            → L1
L1 + STUCK      → L2
L2 + STUCK      → L3
L3 + STUCK      → L5
L5 + STUCK      → L6
```

**L4 不在普通升级链里**：它只用于检查学生主动给出的步骤——`PARTIAL` / `INCORRECT`
时进入 L4（评价学生已给出的步骤、指出关键位置），而不是走上面的链。
从 L4 再 STUCK 时回到主链的 L5（L4 是"绕出去看一眼学生写的步骤"，不是进度的一级）。

REQUEST_ANSWER 的门槛
---------------------

```text
failed_attempts < 2  → 不允许 L6，只增加帮助（沿链升一级，且封顶 L5）
failed_attempts >= 2 → 可进入 L6，并允许完整教学讲解（allow_final_answer=True）
```

`failed_attempts` 数的是"真的动手做了、但没得出正确最终结果"的次数
（`PARTIAL` / `INCORRECT`，见 `taxonomy.FAILED_ATTEMPT_STATUSES`）。
`STUCK` 与 `REQUEST_ANSWER` **不计入**——否则学生连说两次"不会"再去要答案，
就能绕过"过早要答案"这道保护。

CORRECT 的两种含义
------------------

- 只有"得到最终结果"才是 `CORRECT` → 状态进入 `SOLVED`；
- "只完成了中间步骤"是 `PARTIAL` → **保持 `ACTIVE`**，绝不误判整题完成。

`allow_final_answer` 由提示等级推导
-----------------------------------

基础值取自 V0.6.2 的 `STRATEGY_DEFAULTS`（`DIRECT` / `EXPLAIN` 本来就"直接给内容"，
引导类策略默认不允许），只有进入 L6 时才放开。于是"什么时候可以给完整答案"
这条规则**只有一处**（`_allow_final_answer`），不散落在各个分支的字面量里。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.teaching.errors import InvalidStudentResponseError, InvalidTeachingStateError
from app.teaching.models import TeachingDecision, build_decision
from app.teaching.selector import STRATEGY_DEFAULTS
from app.teaching.state import TeachingState
from app.teaching.taxonomy import (
    ALLOWED_HINT_LEVELS,
    HintLevel,
    StudentResponseStatus,
    TeachingStateStatus,
    TeachingStrategy,
    is_student_response_status,
)

__all__ = [
    "ENTRY_HINT_LEVEL",
    "FINAL_ANSWER_HINT_LEVEL",
    "HINT_ESCALATION_CHAIN",
    "REASON_CORRECT",
    "REASON_INCORRECT",
    "REASON_OFF_TOPIC",
    "REASON_PARTIAL",
    "REASON_REQUEST_DEFERRED",
    "REASON_REQUEST_GRANTED",
    "REASON_STUCK",
    "REASON_STUCK_EXHAUSTED",
    "REASON_STUCK_NO_CHAIN",
    "REASON_UNAVAILABLE",
    "REASON_UNKNOWN",
    "REQUEST_ANSWER_FAILED_ATTEMPTS_THRESHOLD",
    "STEP_CHECK_HINT_LEVEL",
    "TeachingStateMachine",
    "TeachingTransition",
]

#: 进入主升级链的起点（"新题 → L1"）
ENTRY_HINT_LEVEL = HintLevel.L1_DIRECTION
#: 检查学生主动给出的步骤用的等级（**不在**普通升级链上）
STEP_CHECK_HINT_LEVEL = HintLevel.L4_CHECK_STEP
#: 链顶：完整讲解，允许给出最终答案
FINAL_ANSWER_HINT_LEVEL = HintLevel.L6_FULL_SOLUTION

#: 普通升级链：`当前等级 → STUCK 后的下一等级`。
#:
#: 覆盖 L0～L6 全部取值（因此 `HINT_ESCALATION_CHAIN[hint]` 永远有定义，
#: 不需要到处判空）：
#:
#: - `L0 → L1`：L0 是"先把问题问清楚"，学生仍卡住就先给一个方向；
#: - `L1 → L2 → L3 → L5 → L6`：spec 钉死的链，**跳过 L4**；
#: - `L4 → L5`：从"检查步骤"回到主链（L4 是绕行，不是进度的一级）；
#: - `L6 → L6`：到顶了，不再升级。
HINT_ESCALATION_CHAIN: dict[HintLevel, HintLevel] = {
    HintLevel.L0_CLARIFY: HintLevel.L1_DIRECTION,
    HintLevel.L1_DIRECTION: HintLevel.L2_KNOWLEDGE,
    HintLevel.L2_KNOWLEDGE: HintLevel.L3_FIRST_STEP,
    HintLevel.L3_FIRST_STEP: HintLevel.L5_DETAILED_GUIDANCE,
    HintLevel.L4_CHECK_STEP: HintLevel.L5_DETAILED_GUIDANCE,
    HintLevel.L5_DETAILED_GUIDANCE: HintLevel.L6_FULL_SOLUTION,
    HintLevel.L6_FULL_SOLUTION: HintLevel.L6_FULL_SOLUTION,
}

#: 允许进入 L6（完整讲解）所需的 `failed_attempts` 门槛
REQUEST_ANSWER_FAILED_ATTEMPTS_THRESHOLD = 2

# ------------------------------------------------------------------ 原因码

REASON_CORRECT = "correct_solved"
REASON_PARTIAL = "partial_check_step"
REASON_INCORRECT = "incorrect_check_step"
REASON_STUCK = "stuck_escalated"
REASON_STUCK_EXHAUSTED = "stuck_chain_exhausted"
REASON_STUCK_NO_CHAIN = "stuck_no_hint_chain"
REASON_REQUEST_DEFERRED = "request_answer_deferred"
REASON_REQUEST_GRANTED = "request_answer_granted"
REASON_OFF_TOPIC = "off_topic"
REASON_UNKNOWN = "evaluation_unknown"
REASON_UNAVAILABLE = "evaluation_unavailable"

#: 构造契约对象时的来源标识（只进错误详情）
_ORIGIN = "hint_state_machine"


# ------------------------------------------------------------------ 转换结果


@dataclass(frozen=True)
class TeachingTransition:
    """状态机一次转换的结果（不可变）。"""

    #: 下一次该用的教学决策（策略沿用当前状态，只可能改提示等级与答案权限）
    decision: TeachingDecision
    #: 转换后的教学状态：`ACTIVE`（继续）或 `SOLVED`（做完了）
    status: TeachingStateStatus
    #: 转换后的失败次数
    failed_attempts: int
    #: 转换后的连续卡住次数
    stuck_count: int
    #: 触发本次转换的评估结果；`None` 表示评估器没能给出结果
    evaluation: StudentResponseStatus | None

    @property
    def is_solved(self) -> bool:
        """这道题是否已经做完。"""
        return self.status is TeachingStateStatus.SOLVED

    @property
    def hint_level(self) -> HintLevel | None:
        """下一回合的提示等级（取自决策）。"""
        return self.decision.hint_level

    @property
    def allow_final_answer(self) -> bool:
        """下一回合是否允许给出最终答案（取自决策）。"""
        return self.decision.allow_final_answer


# ------------------------------------------------------------------ 内部规则


def _allow_final_answer(strategy: TeachingStrategy, hint_level: HintLevel | None) -> bool:
    """是否允许给出最终答案：策略的默认值，进入 L6 时放开。"""
    if hint_level is FINAL_ANSWER_HINT_LEVEL:
        return True
    return STRATEGY_DEFAULTS[strategy].allow_final_answer


def _escalate(hint_level: HintLevel | None) -> HintLevel:
    """沿主链升一级；`None`（还没进链）视为从 L1 起步。"""
    if hint_level is None:
        return ENTRY_HINT_LEVEL
    return HINT_ESCALATION_CHAIN[hint_level]


def _escalate_below_final(hint_level: HintLevel | None) -> HintLevel:
    """升一级，但**不允许升到 L6**（REQUEST_ANSWER 过早时的"只增加帮助"）。

    已经在 L6 时保持 L6，不回退。
    """
    next_level = _escalate(hint_level)
    if next_level is FINAL_ANSWER_HINT_LEVEL and hint_level is not FINAL_ANSWER_HINT_LEVEL:
        return HintLevel.L5_DETAILED_GUIDANCE
    return next_level


# ------------------------------------------------------------------ 状态机


class TeachingStateMachine:
    """确定性 Hint 状态机。

    它不持有任何外部依赖，也没有可变状态——每次 `advance()` 只看入参，
    所以同一个 `(状态, 评估)` 永远得到同一个结果。
    """

    #: 实现标识，用于日志与调试元数据
    name = "deterministic_hint_state_machine"

    def advance(
        self,
        state: TeachingState,
        evaluation: StudentResponseStatus | None,
    ) -> TeachingTransition:
        """根据当前状态与评估结果，算出下一决策与下一状态。

        - `state` 必须是 `ACTIVE`（只有正在进行的题才谈得上推进）且带 `strategy`，
          否则抛 `InvalidTeachingStateError`；
        - `evaluation` 是 `StudentResponseStatus` 成员或 `None`（评估器没判出），
          其余类型抛 `InvalidStudentResponseError`；
        - 返回值恒为**新对象**，不会改动 `state`。
        """
        if state.status is not TeachingStateStatus.ACTIVE:
            raise InvalidTeachingStateError(
                "只有 ACTIVE 的教学状态才能被推进",
                details={
                    "field": "status",
                    "value": state.status.name,
                    "allowed": [TeachingStateStatus.ACTIVE.name],
                    "origin": _ORIGIN,
                },
            )
        if evaluation is not None and not is_student_response_status(evaluation):
            raise InvalidStudentResponseError(
                "evaluation 必须是 StudentResponseStatus 成员或 None",
                details={
                    "field": "evaluation",
                    "value": type(evaluation).__name__,
                    "allowed": [
                        *[member.name for member in StudentResponseStatus],
                        "null",
                    ],
                    "origin": _ORIGIN,
                },
            )

        strategy = state.strategy
        if strategy is None:  # pragma: no cover - build_state() 保证 ACTIVE 必有策略
            raise InvalidTeachingStateError(
                "ACTIVE 教学状态缺少 strategy，无法推进",
                details={"field": "strategy", "value": None, "origin": _ORIGIN},
            )

        # 这类策略（DIRECT / EXPLAIN）"直接给出内容"，不携带提示等级，
        # 因此没有升级链可走——除了 CORRECT 之外，等级恒为 None。
        carries_hint = bool(ALLOWED_HINT_LEVELS[strategy])

        hint_level = state.hint_level
        failed_attempts = state.failed_attempts
        stuck_count = state.stuck_count
        status = TeachingStateStatus.ACTIVE
        allow_final_answer: bool | None = None  # None = 交给 _allow_final_answer 推导
        reason_code = REASON_UNAVAILABLE

        if evaluation is StudentResponseStatus.CORRECT:
            # 只有"得到最终结果"才是 CORRECT：这道题做完了。
            status = TeachingStateStatus.SOLVED
            allow_final_answer = True
            reason_code = REASON_CORRECT

        elif evaluation is StudentResponseStatus.PARTIAL:
            # 只完成了中间步骤：**保持 ACTIVE**，进入"检查步骤"。
            failed_attempts += 1
            stuck_count = 0
            if carries_hint:
                hint_level = STEP_CHECK_HINT_LEVEL
            reason_code = REASON_PARTIAL

        elif evaluation is StudentResponseStatus.INCORRECT:
            failed_attempts += 1
            stuck_count = 0
            if carries_hint:
                hint_level = STEP_CHECK_HINT_LEVEL
            reason_code = REASON_INCORRECT

        elif evaluation is StudentResponseStatus.STUCK:
            stuck_count += 1
            if carries_hint:
                next_hint = _escalate(hint_level)
                reason_code = (
                    REASON_STUCK_EXHAUSTED if next_hint is hint_level else REASON_STUCK
                )
                hint_level = next_hint
            else:
                reason_code = REASON_STUCK_NO_CHAIN

        elif evaluation is StudentResponseStatus.REQUEST_ANSWER:
            if state.failed_attempts >= REQUEST_ANSWER_FAILED_ATTEMPTS_THRESHOLD:
                # 已经真的尝试并失败过 ≥2 次：允许完整讲解。
                if carries_hint:
                    hint_level = FINAL_ANSWER_HINT_LEVEL
                allow_final_answer = True
                reason_code = REASON_REQUEST_GRANTED
            else:
                # 过早要答案：只增加帮助，但不给 L6。
                if carries_hint:
                    hint_level = _escalate_below_final(hint_level)
                reason_code = REASON_REQUEST_DEFERRED

        elif evaluation is StudentResponseStatus.OFF_TOPIC:
            reason_code = REASON_OFF_TOPIC

        elif evaluation is StudentResponseStatus.UNKNOWN:
            reason_code = REASON_UNKNOWN

        else:
            # evaluation is None：评估器没能给出结果。什么都不动。
            reason_code = REASON_UNAVAILABLE

        if allow_final_answer is None:
            allow_final_answer = _allow_final_answer(strategy, hint_level)

        decision = build_decision(
            strategy=strategy,
            hint_level=hint_level,
            allow_final_answer=allow_final_answer,
            reason_code=reason_code,
            origin=_ORIGIN,
        )
        return TeachingTransition(
            decision=decision,
            status=status,
            failed_attempts=failed_attempts,
            stuck_count=stuck_count,
            evaluation=evaluation,
        )
