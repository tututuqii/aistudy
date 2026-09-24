"""教学词表（`app/teaching/taxonomy.py`）的不变量。

V0.6.1 的策略与提示等级后面会被 V0.6.2～V0.6.6 反复引用（策略选择器、状态机、
Prompt Compiler、消息元数据），有人在某处多写一个、少写一个或改了数值，
都会静默跑偏。这里的用例就是防这件事。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.teaching.taxonomy import (
    ALLOWED_HINT_LEVELS,
    FAILED_ATTEMPT_STATUSES,
    HINT_LEVELS,
    HINT_LEVEL_LABELS,
    INACTIVE_TEACHING_STATUSES,
    MAX_HINT_LEVEL,
    MIN_HINT_LEVEL,
    STRATEGIES,
    STRATEGY_LABELS,
    STUDENT_RESPONSE_LABELS,
    STUDENT_RESPONSE_STATUSES,
    TEACHING_STATUSES,
    TEACHING_STATUS_LABELS,
    TURN_RELATIONS,
    TURN_RELATION_LABELS,
    HintLevel,
    StudentResponseStatus,
    TeachingStateStatus,
    TeachingStrategy,
    TurnRelation,
    hint_level_label,
    hint_levels_allowed_for,
    is_hint_level,
    is_hint_level_allowed,
    is_student_response_status,
    is_teaching_state_status,
    is_teaching_strategy,
    is_turn_relation,
    strategy_label,
    student_response_label,
    teaching_status_label,
    turn_relation_label,
)

#: V0.6.1 提示词里写死的两份枚举，与 `V0.6.1.md` 逐字一致。
#: 故意用字面量再写一遍：**实现里悄悄改了词表，这些用例会失败**。
EXPECTED_STRATEGIES = (
    "DIRECT",
    "EXPLAIN",
    "GUIDED_PROBLEM_SOLVING",
    "WRITING_COACH",
    "WRITING_REVIEW",
    "MISTAKE_ANALYSIS",
    "REVIEW",
    "PRACTICE",
    "GENERAL",
)

EXPECTED_HINT_LEVELS = (
    (0, "L0_CLARIFY"),
    (1, "L1_DIRECTION"),
    (2, "L2_KNOWLEDGE"),
    (3, "L3_FIRST_STEP"),
    (4, "L4_CHECK_STEP"),
    (5, "L5_DETAILED_GUIDANCE"),
    (6, "L6_FULL_SOLUTION"),
)


# ---------------------------------------------------------------- 教学策略


def test_strategies_match_the_spec_exactly() -> None:
    assert tuple(member.name for member in STRATEGIES) == EXPECTED_STRATEGIES


def test_strategy_values_equal_their_names() -> None:
    """成员名即对外规范字符串——稳定序列化就靠这条。"""
    assert all(member.value == member.name for member in STRATEGIES)


def test_strategy_enum_rejects_arbitrary_strings() -> None:
    """枚举必须自己挡住任意字符串，不能靠调用方自觉。"""
    with pytest.raises(KeyError):
        TeachingStrategy["NOT_A_STRATEGY"]
    with pytest.raises(ValueError):
        TeachingStrategy("NOT_A_STRATEGY")
    with pytest.raises(ValueError):
        TeachingStrategy("direct")  # 大小写不宽容


def test_strategy_enum_accepts_canonical_names() -> None:
    assert TeachingStrategy["DIRECT"] is TeachingStrategy.DIRECT
    assert TeachingStrategy("DIRECT") is TeachingStrategy.DIRECT


@pytest.mark.parametrize("strategy", STRATEGIES)
def test_every_strategy_has_a_label(strategy: TeachingStrategy) -> None:
    assert strategy_label(strategy).strip()


def test_strategy_labels_cover_every_member() -> None:
    assert set(STRATEGY_LABELS) == set(STRATEGIES)


# ---------------------------------------------------------------- 提示等级


def test_hint_levels_match_the_spec_exactly() -> None:
    assert tuple((hint.level, hint.name) for hint in HINT_LEVELS) == EXPECTED_HINT_LEVELS


def test_hint_level_bounds_are_zero_and_six() -> None:
    assert MIN_HINT_LEVEL == 0
    assert MAX_HINT_LEVEL == 6
    assert [hint.level for hint in HINT_LEVELS] == list(range(0, 7))


@pytest.mark.parametrize("level", range(0, 7))
def test_from_level_returns_the_matching_member(level: int) -> None:
    member = HintLevel.from_level(level)
    assert member.level == level
    assert member is HintLevel(level)


@pytest.mark.parametrize("level", [-1, 7, 100, 1.0, True, False, "1", None, [1]])
def test_from_level_rejects_out_of_range_and_non_integers(level: object) -> None:
    """布尔要单独挡：`isinstance(True, int)` 为真，不挡会静默变成 L1。"""
    with pytest.raises(ValueError):
        HintLevel.from_level(level)


def test_hint_level_rejects_out_of_range_construction() -> None:
    with pytest.raises(ValueError):
        HintLevel(7)
    with pytest.raises(ValueError):
        HintLevel(-1)


def test_hint_level_name_lookup_is_strict() -> None:
    assert HintLevel["L3_FIRST_STEP"] is HintLevel.L3_FIRST_STEP
    with pytest.raises(KeyError):
        HintLevel["L7_NOPE"]
    # 成员值是数字，所以"按值"传字符串必然失败——字符串一律走成员名
    with pytest.raises(ValueError):
        HintLevel("L3_FIRST_STEP")


@pytest.mark.parametrize("hint", HINT_LEVELS)
def test_every_hint_level_has_a_label(hint: HintLevel) -> None:
    assert hint_level_label(hint)
    assert hint.level == hint.value


def test_hint_level_labels_cover_every_member() -> None:
    assert set(HINT_LEVEL_LABELS) == set(HINT_LEVELS)


def test_hint_level_label_of_none_is_none() -> None:
    assert hint_level_label(None) is None


# ------------------------------------------------- 策略 × 提示等级：合法性


def test_allowed_hint_levels_covers_every_strategy() -> None:
    """漏一个策略，`build_decision` 就会对那个策略 KeyError——钉住完整性。"""
    assert set(ALLOWED_HINT_LEVELS) == set(STRATEGIES)


def test_direct_and_explain_do_not_carry_hint_levels() -> None:
    """V0.6.2 的默认决策与 V0.6.6 的验收都钉死了：这两个策略直接给内容。"""
    assert hint_levels_allowed_for(TeachingStrategy.DIRECT) == frozenset()
    assert hint_levels_allowed_for(TeachingStrategy.EXPLAIN) == frozenset()


@pytest.mark.parametrize(
    "strategy",
    [
        TeachingStrategy.GUIDED_PROBLEM_SOLVING,
        TeachingStrategy.WRITING_COACH,
        TeachingStrategy.WRITING_REVIEW,
        TeachingStrategy.MISTAKE_ANALYSIS,
        TeachingStrategy.REVIEW,
        TeachingStrategy.PRACTICE,
        TeachingStrategy.GENERAL,
    ],
)
def test_other_strategies_stay_open_to_every_level(strategy: TeachingStrategy) -> None:
    """本版本不替后续版本收紧：它们的提示语义由 V0.6.4/V0.6.5 决定。"""
    assert hint_levels_allowed_for(strategy) == frozenset(HINT_LEVELS)


@pytest.mark.parametrize("strategy", STRATEGIES)
def test_none_hint_level_is_always_allowed(strategy: TeachingStrategy) -> None:
    """契约明确允许提示等级为空。"""
    assert is_hint_level_allowed(strategy, None) is True


@pytest.mark.parametrize("hint", HINT_LEVELS)
def test_hint_level_is_rejected_for_direct(hint: HintLevel) -> None:
    assert is_hint_level_allowed(TeachingStrategy.DIRECT, hint) is False
    assert is_hint_level_allowed(TeachingStrategy.EXPLAIN, hint) is False


@pytest.mark.parametrize("hint", HINT_LEVELS)
def test_hint_level_is_allowed_for_guided(hint: HintLevel) -> None:
    assert is_hint_level_allowed(TeachingStrategy.GUIDED_PROBLEM_SOLVING, hint) is True


# ---------------------------------------------------------------- 单一定义源


def test_strategy_names_are_declared_in_exactly_one_module() -> None:
    """词表只能有一份。别处再定义一次同名成员就会被这条抓住。"""
    app_root = Path(__file__).resolve().parents[1] / "app"
    offenders = [
        path.relative_to(app_root).as_posix()
        for path in app_root.rglob("*.py")
        if "GUIDED_PROBLEM_SOLVING = " in path.read_text(encoding="utf-8")
    ]
    assert offenders == ["teaching/taxonomy.py"]


def test_hint_levels_are_declared_in_exactly_one_module() -> None:
    app_root = Path(__file__).resolve().parents[1] / "app"
    offenders = [
        path.relative_to(app_root).as_posix()
        for path in app_root.rglob("*.py")
        if "L6_FULL_SOLUTION = " in path.read_text(encoding="utf-8")
    ]
    assert offenders == ["teaching/taxonomy.py"]


# ---------------------------------------------------------------- 类型判定


def test_strategy_predicate() -> None:
    assert is_teaching_strategy(TeachingStrategy.DIRECT) is True
    assert is_teaching_strategy("DIRECT") is False
    assert is_teaching_strategy(None) is False


def test_hint_level_predicate() -> None:
    assert is_hint_level(HintLevel.L1_DIRECTION) is True
    assert is_hint_level("L1_DIRECTION") is False
    assert is_hint_level(1) is False
    assert is_hint_level(None) is False


def test_enums_do_not_blur_into_each_other() -> None:
    """策略与提示等级是两套枚举，不能互相冒充。"""
    assert is_teaching_strategy(HintLevel.L1_DIRECTION) is False
    assert is_hint_level(TeachingStrategy.DIRECT) is False
    assert TeachingStrategy.DIRECT != HintLevel.L1_DIRECTION
    # V0.6.4 的学生回答状态同样不能与它们混为一谈
    assert is_student_response_status(HintLevel.L1_DIRECTION) is False
    assert is_student_response_status(TeachingStateStatus.ACTIVE) is False
    assert is_teaching_state_status(StudentResponseStatus.STUCK) is False
    assert is_turn_relation(StudentResponseStatus.REQUEST_ANSWER) is False
    assert StudentResponseStatus.STUCK != TeachingStateStatus.ACTIVE
    assert StudentResponseStatus.REQUEST_ANSWER != TurnRelation.CONTROL


# ------------------------------------------------- 教学状态与回合关系（V0.6.3）

#: 与 `V0.6.3.md` 逐字一致的两份枚举。同样故意用字面量再写一遍。
EXPECTED_TEACHING_STATUSES = ("IDLE", "ACTIVE", "SOLVED", "ABANDONED")

EXPECTED_TURN_RELATIONS = ("FOLLOW_UP", "NEW_QUESTION", "CONTROL")


def test_teaching_statuses_match_the_spec_exactly() -> None:
    assert tuple(member.name for member in TEACHING_STATUSES) == EXPECTED_TEACHING_STATUSES
    assert TEACHING_STATUSES == tuple(TeachingStateStatus)


def test_teaching_status_values_equal_their_names() -> None:
    """成员名就是落库与进接口的规范字符串。"""
    for member in TeachingStateStatus:
        assert member.value == member.name
        assert TeachingStateStatus[member.name] is member


@pytest.mark.parametrize("bogus", ["BOGUS", "active", "Idle", "空闲", ""])
def test_teaching_status_rejects_arbitrary_strings(bogus: str) -> None:
    with pytest.raises(KeyError):
        TeachingStateStatus[bogus]
    with pytest.raises(ValueError):
        TeachingStateStatus(bogus)


def test_turn_relations_match_the_spec_exactly() -> None:
    assert tuple(member.name for member in TURN_RELATIONS) == EXPECTED_TURN_RELATIONS
    assert TURN_RELATIONS == tuple(TurnRelation)
    for member in TurnRelation:
        assert member.value == member.name


@pytest.mark.parametrize("bogus", ["BOGUS", "follow_up", "追问", ""])
def test_turn_relation_rejects_arbitrary_strings(bogus: str) -> None:
    with pytest.raises(KeyError):
        TurnRelation[bogus]
    with pytest.raises(ValueError):
        TurnRelation(bogus)


@pytest.mark.parametrize("member", TEACHING_STATUSES)
def test_every_teaching_status_has_a_label(member: TeachingStateStatus) -> None:
    assert TEACHING_STATUS_LABELS[member]
    assert teaching_status_label(member) == TEACHING_STATUS_LABELS[member]


@pytest.mark.parametrize("member", TURN_RELATIONS)
def test_every_turn_relation_has_a_label(member: TurnRelation) -> None:
    assert TURN_RELATION_LABELS[member]
    assert turn_relation_label(member) == TURN_RELATION_LABELS[member]


def test_label_tables_cover_every_member_and_have_no_duplicates() -> None:
    assert set(TEACHING_STATUS_LABELS) == set(TeachingStateStatus)
    assert set(TURN_RELATION_LABELS) == set(TurnRelation)
    assert set(STUDENT_RESPONSE_LABELS) == set(StudentResponseStatus)
    assert len(set(TEACHING_STATUS_LABELS.values())) == len(TeachingStateStatus)
    assert len(set(TURN_RELATION_LABELS.values())) == len(TurnRelation)
    assert len(set(STUDENT_RESPONSE_LABELS.values())) == len(StudentResponseStatus)


def test_inactive_statuses_are_exactly_the_non_active_ones() -> None:
    assert INACTIVE_TEACHING_STATUSES == frozenset(TEACHING_STATUSES) - {
        TeachingStateStatus.ACTIVE
    }


def test_teaching_status_and_relation_are_declared_in_exactly_one_module() -> None:
    """状态与关系的取值也只有一处定义——和策略一样，别处不许再抄一份。

    token 带缩进：数据层有一份同名的**字符串常量**（`TEACHING_STATE_IDLE`），
    那是给 SQL 用的，不是第二份词表。
    """
    app_root = Path(__file__).resolve().parents[1] / "app"
    # `mistake/states.py` 是**另一个**枚举（错题工作流的阶段，V0.6.7）：
    # 它与教学状态回答不同的问题，`states.py` 模块文档里写明了为什么
    # 不复用教学状态机的枚举。所以期望值按 token 逐个给出——
    # 除下面这四个之外，任何地方再出现同名成员都算抄袭。
    expected_offenders: dict[str, set[str]] = {
        "    IDLE = ": {"teaching/taxonomy.py"},
        "    ABANDONED = ": {"mistake/states.py", "teaching/taxonomy.py"},
        "    FOLLOW_UP = ": {"teaching/taxonomy.py"},
        "    NEW_QUESTION = ": {"teaching/taxonomy.py"},
    }
    for token, expected in expected_offenders.items():
        offenders = {
            path.relative_to(app_root).as_posix()
            for path in app_root.rglob("*.py")
            if token in path.read_text(encoding="utf-8")
        }
        assert offenders == expected, token


# ------------------------------------------------- 学生回答状态（V0.6.4）

#: 与 `V0.6.4.md` 逐字一致的一份枚举。同样故意用字面量再写一遍。
EXPECTED_STUDENT_RESPONSE_STATUSES = (
    "CORRECT",
    "PARTIAL",
    "INCORRECT",
    "STUCK",
    "REQUEST_ANSWER",
    "OFF_TOPIC",
    "UNKNOWN",
)


def test_student_response_statuses_match_the_spec_exactly() -> None:
    assert (
        tuple(member.name for member in STUDENT_RESPONSE_STATUSES)
        == EXPECTED_STUDENT_RESPONSE_STATUSES
    )
    assert STUDENT_RESPONSE_STATUSES == tuple(StudentResponseStatus)


def test_student_response_status_values_equal_their_names() -> None:
    """成员名就是要写进 `TeachingState.last_evaluation` 的规范字符串。"""
    for member in StudentResponseStatus:
        assert member.value == member.name
        assert StudentResponseStatus[member.name] is member


@pytest.mark.parametrize("bogus", ["BOGUS", "correct", "Correct", "卡住了", ""])
def test_student_response_status_rejects_arbitrary_strings(bogus: str) -> None:
    with pytest.raises(KeyError):
        StudentResponseStatus[bogus]
    with pytest.raises(ValueError):
        StudentResponseStatus(bogus)


@pytest.mark.parametrize("member", STUDENT_RESPONSE_STATUSES)
def test_every_student_response_status_has_a_label(member: StudentResponseStatus) -> None:
    assert STUDENT_RESPONSE_LABELS[member]
    assert student_response_label(member) == STUDENT_RESPONSE_LABELS[member]


def test_student_response_status_predicate() -> None:
    assert is_student_response_status(StudentResponseStatus.STUCK) is True
    assert is_student_response_status("STUCK") is False
    assert is_student_response_status(None) is False
    assert is_student_response_status(TeachingStateStatus.ACTIVE) is False


def test_failed_attempt_statuses_are_exactly_partial_and_incorrect() -> None:
    """`failed_attempts` 的口径：只有"动手做了但没做对"才计数。

    `STUCK`（没动手）与 `REQUEST_ANSWER`（直接要答案）都**不**计入——
    否则"连说两次不会再要答案"就能绕过"过早要答案"的保护。
    """
    assert FAILED_ATTEMPT_STATUSES == {
        StudentResponseStatus.PARTIAL,
        StudentResponseStatus.INCORRECT,
    }
    assert StudentResponseStatus.STUCK not in FAILED_ATTEMPT_STATUSES
    assert StudentResponseStatus.REQUEST_ANSWER not in FAILED_ATTEMPT_STATUSES
    assert StudentResponseStatus.CORRECT not in FAILED_ATTEMPT_STATUSES


def test_student_response_status_is_declared_in_exactly_one_module() -> None:
    """学生回答状态也只有一处定义——和策略、状态、关系一样。"""
    app_root = Path(__file__).resolve().parents[1] / "app"
    for token in ("    CORRECT = ", "    REQUEST_ANSWER = ", "    OFF_TOPIC = "):
        offenders = [
            path.relative_to(app_root).as_posix()
            for path in app_root.rglob("*.py")
            if token in path.read_text(encoding="utf-8")
        ]
        assert offenders == ["teaching/taxonomy.py"], token


def test_state_and_relation_predicates() -> None:
    assert is_teaching_state_status(TeachingStateStatus.ACTIVE) is True
    assert is_teaching_state_status("ACTIVE") is False
    assert is_teaching_state_status(TurnRelation.CONTROL) is False
    assert is_turn_relation(TurnRelation.CONTROL) is True
    assert is_turn_relation("CONTROL") is False
    assert is_turn_relation(TeachingStateStatus.IDLE) is False


def test_the_four_enum_sets_do_not_blur_into_each_other() -> None:
    assert TeachingStateStatus.ACTIVE != TurnRelation.CONTROL
    assert TeachingStateStatus.ACTIVE != TeachingStrategy.GENERAL
    assert len({TeachingStrategy, HintLevel, TeachingStateStatus, TurnRelation}) == 4
