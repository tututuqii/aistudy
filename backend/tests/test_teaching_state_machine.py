"""Hint 状态机（`app/teaching/state_machine.py`）的行为（V0.6.4）。

V0.6.4 要求"用纯单元测试完整覆盖状态转移，不调用真实 Qwen"，并点名要包含：
**过早要答案、连续卡住、正确中间步骤、最终正确、错误步骤、L4 检查、未知输入**。
本文件逐条覆盖，另外还验：升级链的完整性、计数器的语义（哪些算 failed_attempts）、
`allow_final_answer` 只在 L6 放开、纯函数性，以及 V0.6.6 人工验收的那条链路。

全部不依赖真实模型、真实网络或 API Key。
"""

from __future__ import annotations

import asyncio

import pytest

from app.teaching import (
    FINAL_ANSWER_HINT_LEVEL,
    HINT_ESCALATION_CHAIN,
    HINT_LEVELS,
    REQUEST_ANSWER_FAILED_ATTEMPTS_THRESHOLD,
    STEP_CHECK_HINT_LEVEL,
    HintLevel,
    InvalidStudentResponseError,
    InvalidTeachingStateError,
    RuleBasedStudentResponseEvaluator,
    StudentResponseStatus,
    TeachingStateMachine,
    TeachingStateStatus,
    TeachingStrategy,
    build_state,
)
from app.teaching.state_machine import (
    REASON_CORRECT,
    REASON_INCORRECT,
    REASON_OFF_TOPIC,
    REASON_PARTIAL,
    REASON_REQUEST_DEFERRED,
    REASON_REQUEST_GRANTED,
    REASON_STUCK,
    REASON_STUCK_EXHAUSTED,
    REASON_STUCK_NO_CHAIN,
    REASON_UNAVAILABLE,
    REASON_UNKNOWN,
)

_GUIDED = TeachingStrategy.GUIDED_PROBLEM_SOLVING
_UPDATED_AT = "2026-09-23T00:00:00+00:00"

_MACHINE = TeachingStateMachine()


def make_state(
    hint_level=HintLevel.L1_DIRECTION,
    *,
    failed_attempts: int = 0,
    stuck_count: int = 0,
    strategy: TeachingStrategy = _GUIDED,
    status: str = "ACTIVE",
):
    return build_state(
        session_id="ses-v064",
        status=status,
        strategy=strategy.name,
        hint_level=None if hint_level is None else hint_level.name,
        failed_attempts=failed_attempts,
        stuck_count=stuck_count,
        updated_at=_UPDATED_AT,
    )


def advance(state, evaluation):
    return _MACHINE.advance(state, evaluation)


def classify(message: str) -> StudentResponseStatus | None:
    return asyncio.run(RuleBasedStudentResponseEvaluator().evaluate(message))


def hint_name(transition) -> str | None:
    return None if transition.hint_level is None else transition.hint_level.name


# ------------------------------------------------------------------ 升级链


def test_escalation_chain_covers_every_hint_level() -> None:
    """链对 L0～L6 全都有定义，所以查表永远不需要判空。"""
    assert set(HINT_ESCALATION_CHAIN) == set(HINT_LEVELS)


def test_stuck_chain_is_l1_l2_l3_l5_l6() -> None:
    """spec 固定的升级链，**跳过 L4**。"""
    assert HINT_ESCALATION_CHAIN[HintLevel.L1_DIRECTION] is (
        HintLevel.L2_KNOWLEDGE
    )
    assert HINT_ESCALATION_CHAIN[HintLevel.L2_KNOWLEDGE] is (
        HintLevel.L3_FIRST_STEP
    )
    assert HINT_ESCALATION_CHAIN[HintLevel.L3_FIRST_STEP] is (
        HintLevel.L5_DETAILED_GUIDANCE
    )
    assert HINT_ESCALATION_CHAIN[HintLevel.L5_DETAILED_GUIDANCE] is (
        FINAL_ANSWER_HINT_LEVEL
    )
    assert FINAL_ANSWER_HINT_LEVEL is HintLevel.L6_FULL_SOLUTION


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        (HintLevel.L0_CLARIFY, HintLevel.L1_DIRECTION),
        (HintLevel.L1_DIRECTION, HintLevel.L2_KNOWLEDGE),
        (HintLevel.L2_KNOWLEDGE, HintLevel.L3_FIRST_STEP),
        (HintLevel.L3_FIRST_STEP, HintLevel.L5_DETAILED_GUIDANCE),
        (HintLevel.L4_CHECK_STEP, HintLevel.L5_DETAILED_GUIDANCE),
        (HintLevel.L5_DETAILED_GUIDANCE, FINAL_ANSWER_HINT_LEVEL),
        (FINAL_ANSWER_HINT_LEVEL, FINAL_ANSWER_HINT_LEVEL),
    ],
)
def test_stuck_moves_along_the_fixed_chain(current, expected) -> None:
    transition = advance(make_state(current), StudentResponseStatus.STUCK)
    assert transition.hint_level is expected
    assert transition.status is TeachingStateStatus.ACTIVE


def test_stuck_never_lands_on_l4() -> None:
    """L4 不在普通链上——升级只会落在 L2/L3/L5/L6（或原地不动）。"""
    for current in HINT_LEVELS:
        transition = advance(make_state(current), StudentResponseStatus.STUCK)
        assert transition.hint_level is not HintLevel.L4_CHECK_STEP


def test_stuck_at_the_top_stays_there_and_says_so() -> None:
    transition = advance(
        make_state(FINAL_ANSWER_HINT_LEVEL), StudentResponseStatus.STUCK
    )
    assert transition.hint_level is FINAL_ANSWER_HINT_LEVEL
    assert transition.decision.reason_code == REASON_STUCK_EXHAUSTED


def test_stuck_from_l4_returns_to_the_main_chain() -> None:
    """L4 是"绕出去检查学生的步骤"，不是进度的一级；再卡住就回主链的 L5。"""
    transition = advance(
        make_state(HintLevel.L4_CHECK_STEP), StudentResponseStatus.STUCK
    )
    assert transition.hint_level is HintLevel.L5_DETAILED_GUIDANCE
    assert transition.decision.reason_code == REASON_STUCK


def test_consecutive_stuck_walks_the_whole_chain() -> None:
    """连续卡住：一路走到 L6，并且只有 L6 允许给最终答案。"""
    hint = HintLevel.L1_DIRECTION
    seen: list[str | None] = []
    allow: list[bool] = []
    for _ in range(5):
        transition = advance(make_state(hint, stuck_count=len(seen)), StudentResponseStatus.STUCK)
        seen.append(hint_name(transition))
        allow.append(transition.allow_final_answer)
        hint = transition.hint_level
    assert seen == [
        "L2_KNOWLEDGE",
        "L3_FIRST_STEP",
        "L5_DETAILED_GUIDANCE",
        "L6_FULL_SOLUTION",
        "L6_FULL_SOLUTION",
    ]
    assert allow == [False, False, False, True, True]


# ------------------------------------------------------------------ 计数器


def test_stuck_counts_a_streak_but_not_a_failed_attempt() -> None:
    """`STUCK` 不是"动手做了但没做对"，所以**不**计入 failed_attempts。

    否则连说两次"不会"再要答案就能绕过"过早要答案"的保护。
    """
    transition = advance(
        make_state(HintLevel.L1_DIRECTION, stuck_count=2, failed_attempts=1),
        StudentResponseStatus.STUCK,
    )
    assert transition.stuck_count == 3
    assert transition.failed_attempts == 1


def test_partial_counts_a_failed_attempt_and_resets_the_streak() -> None:
    transition = advance(
        make_state(HintLevel.L1_DIRECTION, failed_attempts=1, stuck_count=3),
        StudentResponseStatus.PARTIAL,
    )
    assert transition.failed_attempts == 2
    assert transition.stuck_count == 0


def test_incorrect_counts_a_failed_attempt_and_resets_the_streak() -> None:
    transition = advance(
        make_state(HintLevel.L1_DIRECTION, failed_attempts=0, stuck_count=1),
        StudentResponseStatus.INCORRECT,
    )
    assert transition.failed_attempts == 1
    assert transition.stuck_count == 0


def test_correct_does_not_touch_the_counters() -> None:
    transition = advance(
        make_state(HintLevel.L2_KNOWLEDGE, failed_attempts=2, stuck_count=1),
        StudentResponseStatus.CORRECT,
    )
    assert (transition.failed_attempts, transition.stuck_count) == (2, 1)


def test_request_answer_does_not_count_as_a_failed_attempt() -> None:
    transition = advance(
        make_state(HintLevel.L2_KNOWLEDGE, failed_attempts=1),
        StudentResponseStatus.REQUEST_ANSWER,
    )
    assert transition.failed_attempts == 1


# ------------------------------------------------- 正确 / 中间步骤 / 错误步骤


def test_final_correct_solves_the_question() -> None:
    transition = advance(
        make_state(HintLevel.L3_FIRST_STEP), StudentResponseStatus.CORRECT
    )
    assert transition.status is TeachingStateStatus.SOLVED
    assert transition.is_solved is True
    assert transition.allow_final_answer is True
    assert transition.decision.reason_code == REASON_CORRECT


def test_intermediate_correct_steps_do_not_solve_the_question() -> None:
    """spec：只完成中间步骤时**不得**误判整题完成。"""
    for hint in HINT_LEVELS:
        transition = advance(make_state(hint), StudentResponseStatus.PARTIAL)
        assert transition.status is TeachingStateStatus.ACTIVE
        assert transition.is_solved is False


def test_partial_enters_step_check_l4() -> None:
    transition = advance(
        make_state(HintLevel.L2_KNOWLEDGE), StudentResponseStatus.PARTIAL
    )
    assert transition.hint_level is HintLevel.L4_CHECK_STEP
    assert transition.allow_final_answer is False
    assert transition.decision.reason_code == REASON_PARTIAL


def test_incorrect_enters_step_check_l4() -> None:
    transition = advance(
        make_state(HintLevel.L1_DIRECTION), StudentResponseStatus.INCORRECT
    )
    assert transition.hint_level is HintLevel.L4_CHECK_STEP
    assert transition.status is TeachingStateStatus.ACTIVE
    assert transition.allow_final_answer is False
    assert transition.decision.reason_code == REASON_INCORRECT


# ------------------------------------------------------------ 过早要答案


@pytest.mark.parametrize("failed_attempts", [0, 1])
def test_premature_request_answer_is_deferred(failed_attempts: int) -> None:
    """failed_attempts < 2：不允许 L6，只增加帮助。"""
    transition = advance(
        make_state(
            HintLevel.L1_DIRECTION, failed_attempts=failed_attempts
        ),
        StudentResponseStatus.REQUEST_ANSWER,
    )
    assert transition.hint_level is not FINAL_ANSWER_HINT_LEVEL
    assert transition.allow_final_answer is False
    assert transition.decision.reason_code == REASON_REQUEST_DEFERRED


def test_deferred_request_answer_still_increases_help() -> None:
    transition = advance(
        make_state(HintLevel.L1_DIRECTION), StudentResponseStatus.REQUEST_ANSWER
    )
    assert transition.hint_level is HintLevel.L2_KNOWLEDGE


def test_deferred_request_answer_is_capped_below_l6() -> None:
    """从 L5 再"只增加帮助"也不能跳到 L6——封顶在 L5。"""
    transition = advance(
        make_state(HintLevel.L5_DETAILED_GUIDANCE),
        StudentResponseStatus.REQUEST_ANSWER,
    )
    assert transition.hint_level is HintLevel.L5_DETAILED_GUIDANCE
    assert transition.allow_final_answer is False


@pytest.mark.parametrize("failed_attempts", [2, 3, 10])
def test_request_answer_is_granted_after_enough_failures(failed_attempts: int) -> None:
    """failed_attempts >= 2：可进入 L6 并允许完整教学讲解。"""
    transition = advance(
        make_state(
            HintLevel.L2_KNOWLEDGE, failed_attempts=failed_attempts
        ),
        StudentResponseStatus.REQUEST_ANSWER,
    )
    assert transition.hint_level is FINAL_ANSWER_HINT_LEVEL
    assert transition.allow_final_answer is True
    assert transition.decision.reason_code == REASON_REQUEST_GRANTED


def test_request_answer_threshold_is_two() -> None:
    assert REQUEST_ANSWER_FAILED_ATTEMPTS_THRESHOLD == 2


# ------------------------------------------------------ 未知 / 跑题 / 判不出


@pytest.mark.parametrize(
    ("evaluation", "reason"),
    [
        (StudentResponseStatus.OFF_TOPIC, REASON_OFF_TOPIC),
        (StudentResponseStatus.UNKNOWN, REASON_UNKNOWN),
        (None, REASON_UNAVAILABLE),
    ],
)
def test_unknown_input_does_not_advance_the_state(evaluation, reason) -> None:
    state = make_state(
        HintLevel.L2_KNOWLEDGE, failed_attempts=1, stuck_count=2
    )
    transition = advance(state, evaluation)
    assert transition.hint_level is HintLevel.L2_KNOWLEDGE
    assert transition.status is TeachingStateStatus.ACTIVE
    assert (transition.failed_attempts, transition.stuck_count) == (1, 2)
    assert transition.evaluation is evaluation
    assert transition.decision.reason_code == reason


# ------------------------------------------------------ allow_final_answer


@pytest.mark.parametrize("hint", HINT_LEVELS)
def test_allow_final_answer_opens_only_at_l6_for_guided_strategies(hint) -> None:
    state = make_state(hint, failed_attempts=1)
    # OFF_TOPIC 不改变等级，用来观察"当前等级"对应的答案权限
    transition = advance(state, StudentResponseStatus.OFF_TOPIC)
    assert transition.allow_final_answer is (hint is FINAL_ANSWER_HINT_LEVEL)


def test_direct_strategy_always_allows_the_answer() -> None:
    """`DIRECT` / `EXPLAIN` 本来就是"直接给内容"，不携带提示等级。"""
    state = make_state(None, strategy=TeachingStrategy.DIRECT)
    transition = advance(state, StudentResponseStatus.STUCK)
    assert transition.hint_level is None
    assert transition.allow_final_answer is True
    assert transition.decision.reason_code == REASON_STUCK_NO_CHAIN


def test_direct_strategy_has_no_step_check_either() -> None:
    state = make_state(None, strategy=TeachingStrategy.EXPLAIN)
    transition = advance(state, StudentResponseStatus.INCORRECT)
    assert transition.hint_level is None
    assert transition.decision.reason_code == REASON_INCORRECT


def test_direct_strategy_still_reaches_solved() -> None:
    state = make_state(None, strategy=TeachingStrategy.DIRECT)
    transition = advance(state, StudentResponseStatus.CORRECT)
    assert transition.status is TeachingStateStatus.SOLVED


# ------------------------------------------------------------------ 契约


def test_transition_status_is_only_active_or_solved() -> None:
    """状态机不会产生 IDLE / ABANDONED——那两种只来自 reset 与新题。"""
    seen = set()
    for evaluation in [*StudentResponseStatus, None]:
        for hint in HINT_LEVELS:
            seen.add(advance(make_state(hint), evaluation).status)
    assert seen == {TeachingStateStatus.ACTIVE, TeachingStateStatus.SOLVED}


def test_only_an_active_state_can_be_advanced() -> None:
    for status in ("IDLE", "SOLVED", "ABANDONED"):
        state = make_state(status=status)
        with pytest.raises(InvalidTeachingStateError):
            advance(state, StudentResponseStatus.STUCK)


def test_unknown_evaluation_object_is_rejected() -> None:
    with pytest.raises(InvalidStudentResponseError):
        advance(make_state(), "CORRECT")  # type: ignore[arg-type]
    with pytest.raises(InvalidStudentResponseError):
        advance(make_state(), 1)  # type: ignore[arg-type]


def test_machine_does_not_mutate_the_input_state() -> None:
    state = make_state(
        HintLevel.L1_DIRECTION, failed_attempts=1, stuck_count=1
    )
    advance(state, StudentResponseStatus.STUCK)
    assert state.hint_level is HintLevel.L1_DIRECTION
    assert (state.failed_attempts, state.stuck_count) == (1, 1)
    assert state.status is TeachingStateStatus.ACTIVE


def test_machine_is_deterministic() -> None:
    state = make_state(HintLevel.L2_KNOWLEDGE, failed_attempts=1)
    first = advance(state, StudentResponseStatus.INCORRECT)
    second = advance(state, StudentResponseStatus.INCORRECT)
    assert first == second


def test_transition_is_frozen() -> None:
    transition = advance(make_state(), StudentResponseStatus.STUCK)
    with pytest.raises(Exception):
        transition.status = TeachingStateStatus.SOLVED  # type: ignore[misc]


def test_machine_has_a_stable_name() -> None:
    assert TeachingStateMachine.name == "deterministic_hint_state_machine"


# ------------------------------------------------- 端到端（纯逻辑，不调模型）


def test_v066_acceptance_chain_stuck_only() -> None:
    """V0.6.6 的人工验收链路：新题 L1 → 不知道 L2 → 还是不会 L3 → 完全不会 L5
    → 还是没懂，完整讲一次 L6（并允许完整讲解）。"""
    hint = HintLevel.L1_DIRECTION
    expected = [
        ("不知道", "L2_KNOWLEDGE", False),
        ("还是不会", "L3_FIRST_STEP", False),
        ("完全不会", "L5_DETAILED_GUIDANCE", False),
        ("还是没懂，完整讲一次", "L6_FULL_SOLUTION", True),
    ]
    for message, want_hint, want_allow in expected:
        evaluation = classify(message)
        assert evaluation is StudentResponseStatus.STUCK, message
        transition = advance(make_state(hint), evaluation)
        assert hint_name(transition) == want_hint, message
        assert transition.allow_final_answer is want_allow, message
        hint = transition.hint_level


def test_early_answer_request_is_blocked_then_granted_after_real_attempts() -> None:
    """过早要答案 → 不给；真的错了两次再要 → 给完整讲解。"""
    hint = HintLevel.L1_DIRECTION
    failed = 0

    early = advance(
        make_state(hint, failed_attempts=failed), classify("告诉我答案")
    )
    assert early.hint_level is not FINAL_ANSWER_HINT_LEVEL
    assert early.allow_final_answer is False

    # 学生真的动手做了两次（都错）
    for _wrong in ("x=3", "x=8"):
        wrong_transition = advance(
            make_state(hint, failed_attempts=failed), StudentResponseStatus.INCORRECT
        )
        hint = wrong_transition.hint_level
        failed = wrong_transition.failed_attempts

    assert failed == 2
    granted = advance(make_state(hint, failed_attempts=failed), classify("告诉我答案"))
    assert granted.hint_level is FINAL_ANSWER_HINT_LEVEL
    assert granted.allow_final_answer is True
    assert granted.decision.reason_code == REASON_REQUEST_GRANTED


def test_transitions_always_produce_a_canonical_reason_code() -> None:
    """原因码必须短、无空白——契约层会挡，这里再确认一次不被绕过。"""
    for evaluation in [*StudentResponseStatus, None]:
        for hint in HINT_LEVELS:
            code = advance(make_state(hint), evaluation).decision.reason_code
            assert code and code == code.strip()
            assert " " not in code and len(code) <= 64
