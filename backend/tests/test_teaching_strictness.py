"""教学严格程度（V1.0）：只改 Hint 升级节奏，别的一律不许动。

这一版家长能碰教学侧的**唯一**旋钮。所以这个文件的核心不是"三档各表现什么"，
而是把两件事钉住：

1. **标准档与 V0.6.4 冻结行为逐格相同**——穷举全部（状态 × 评估 × 等级）组合，
   与"不传 strictness"的老调用一一比对。 任何一条不一致，都等于改了教法。
2. **另两档只改等级到达的快慢**：策略、`failed_attempts` 口径、
   `allow_final_answer` 的推导、`PARTIAL`/`INCORRECT` 进 L4、
   `REQUEST_ANSWER` 的 L6 门槛，三档必须完全一致。
"""

from __future__ import annotations

import dataclasses

import pytest

from app.teaching.errors import InvalidTeachingStrictnessError
from app.teaching.state import TeachingState, build_state
from app.teaching.state_machine import (
    HINT_CADENCES,
    HINT_ESCALATION_CHAIN,
    REASON_STUCK,
    REASON_STUCK_HELD,
    FINAL_ANSWER_HINT_LEVEL,
    HintCadence,
    TeachingStateMachine,
)
from app.teaching.taxonomy import (
    ALLOWED_HINT_LEVELS,
    DEFAULT_TEACHING_STRICTNESS,
    TEACHING_STRICTNESS_LABELS,
    HintLevel,
    StudentResponseStatus,
    TeachingStrategy,
    TeachingStrictness,
    is_teaching_strictness,
    strictness_label,
)

ALL_STRICTNESS: tuple[TeachingStrictness, ...] = tuple(TeachingStrictness)
ALL_EVALUATIONS: tuple[StudentResponseStatus | None, ...] = (
    None,
    *tuple(StudentResponseStatus),
)
HINTED_STRATEGIES = [
    strategy for strategy in TeachingStrategy if ALLOWED_HINT_LEVELS[strategy]
]
#: 不带提示等级的策略由**合法性表**说了算（DIRECT / EXPLAIN），
#: 不是由"默认等级恰好是 None"说了算——状态机读的就是前者。
PLAIN_STRATEGIES = [
    strategy
    for strategy in TeachingStrategy
    if not ALLOWED_HINT_LEVELS[strategy]
]


#: 一个"需要引导、会带提示等级"的策略：状态机只推进这一类
_GUIDED = TeachingStrategy.GUIDED_PROBLEM_SOLVING
#: 一个"直接给内容、不带提示等级"的策略
_PLAIN = TeachingStrategy.DIRECT


def make_state(
    *,
    strategy: TeachingStrategy = _GUIDED,
    hint_level: HintLevel | None = HintLevel.L1_DIRECTION,
    stuck_count: int = 0,
    failed_attempts: int = 0,
) -> TeachingState:
    # 状态构造只有一条路（`build_state`），测试也不绕过它
    return build_state(
        session_id="ses-v100",
        status="ACTIVE",
        strategy=strategy.name,
        anchor_message_id=1,
        hint_level=None if hint_level is None else hint_level.name,
        failed_attempts=failed_attempts,
        stuck_count=stuck_count,
        updated_at="2026-09-25T10:00:00+08:00",
    )


# ---------------------------------------------------------------- 词表本身


def test_strictness_members_are_the_three_spec_values() -> None:
    assert [member.name for member in TeachingStrictness] == [
        "LENIENT",
        "STANDARD",
        "STRICT",
    ]
    # 成员名即对外规范字符串（与教学包其它枚举同一规矩：按名字解析）
    assert [member.value for member in TeachingStrictness] == [
        member.name for member in TeachingStrictness
    ]


def test_strictness_labels_cover_every_member() -> None:
    assert set(TEACHING_STRICTNESS_LABELS) == set(TeachingStrictness)
    assert {strictness_label(member) for member in TeachingStrictness} == {
        "宽松",
        "标准",
        "严格",
    }


def test_default_strictness_is_the_one_that_changes_nothing() -> None:
    """默认必须是"标准"：它等于 V0.6.4 起冻结的行为，新参数不该改变没用它的人。"""
    assert DEFAULT_TEACHING_STRICTNESS is TeachingStrictness.STANDARD
    standard = HINT_CADENCES[TeachingStrictness.STANDARD]
    assert (standard.stuck_per_escalation, standard.hint_steps_per_escalation) == (1, 1)


def test_strictness_predicate_only_accepts_members() -> None:
    assert is_teaching_strictness(TeachingStrictness.STRICT)
    assert not is_teaching_strictness("STRICT")
    assert not is_teaching_strictness(None)


def test_cadence_table_covers_every_strictness() -> None:
    assert set(HINT_CADENCES) == set(TeachingStrictness)
    for cadence in HINT_CADENCES.values():
        assert cadence.stuck_per_escalation >= 1
        assert cadence.hint_steps_per_escalation >= 1


# ---------------------------------------------------------------- 标准档不变


@pytest.mark.parametrize("evaluation", ALL_EVALUATIONS)
@pytest.mark.parametrize("hint", [None, *list(HintLevel)])
def test_standard_matches_the_call_without_the_new_argument(
    evaluation: StudentResponseStatus | None, hint: HintLevel | None
) -> None:
    """穷举：传 STANDARD 与根本不传这个参数，结果必须一模一样。"""
    machine = TeachingStateMachine()
    state = make_state(hint_level=hint)

    legacy = machine.advance(state, evaluation)
    explicit = machine.advance(state, evaluation, TeachingStrictness.STANDARD)
    defaulted = machine.advance(state, evaluation, None)

    assert dataclasses.asdict(legacy) == dataclasses.asdict(explicit)
    assert dataclasses.asdict(legacy) == dataclasses.asdict(defaulted)


# ---------------------------------------------------------------- 节奏确实变了


def test_lenient_moves_two_chain_steps_per_stuck() -> None:
    machine = TeachingStateMachine()
    state = make_state(hint_level=HintLevel.L1_DIRECTION, stuck_count=0)

    moved = machine.advance(state, StudentResponseStatus.STUCK, TeachingStrictness.LENIENT)

    # L1 沿链两步：L1 → L2 → L3
    assert moved.hint_level is HintLevel.L3_FIRST_STEP
    assert moved.decision.reason_code == REASON_STUCK


def test_strict_holds_the_first_stuck_then_escalates() -> None:
    machine = TeachingStateMachine()
    first = machine.advance(
        make_state(hint_level=HintLevel.L1_DIRECTION, stuck_count=0),
        StudentResponseStatus.STUCK,
        TeachingStrictness.STRICT,
    )
    assert first.hint_level is HintLevel.L1_DIRECTION, "第一次卡住不该升级"
    assert first.stuck_count == 1
    assert first.decision.reason_code == REASON_STUCK_HELD

    second = machine.advance(
        make_state(hint_level=HintLevel.L1_DIRECTION, stuck_count=1),
        StudentResponseStatus.STUCK,
        TeachingStrictness.STRICT,
    )
    assert second.hint_level is HintLevel.L2_KNOWLEDGE
    assert second.stuck_count == 2
    assert second.decision.reason_code == REASON_STUCK


def test_lenient_reaches_the_top_of_the_chain_and_stops_there() -> None:
    """链顶仍然是 L6：往前走几步都不许越过链的终点。"""
    machine = TeachingStateMachine()
    state = make_state(hint_level=HintLevel.L5_DETAILED_GUIDANCE)

    moved = machine.advance(state, StudentResponseStatus.STUCK, TeachingStrictness.LENIENT)

    assert moved.hint_level is FINAL_ANSWER_HINT_LEVEL
    further = machine.advance(
        make_state(hint_level=FINAL_ANSWER_HINT_LEVEL),
        StudentResponseStatus.STUCK,
        TeachingStrictness.LENIENT,
    )
    assert further.hint_level is FINAL_ANSWER_HINT_LEVEL
    assert further.decision.reason_code == "stuck_chain_exhausted"


@pytest.mark.parametrize("strictness", ALL_STRICTNESS)
def test_every_stuck_lands_on_the_fixed_chain(strictness: TeachingStrictness) -> None:
    """落点只有两种：固定链上的某一级，或"这一次先不升"原地保持。

    不许出现第三种（自造等级），也不许在严格档"往回退一级"——退回去会让
    学生已经得到的帮助凭空消失。
    """
    machine = TeachingStateMachine()
    for start in (None, *list(HintLevel)):
        moved = machine.advance(
            make_state(hint_level=start), StudentResponseStatus.STUCK, strictness
        )
        if moved.decision.reason_code == REASON_STUCK_HELD:
            assert moved.hint_level is start, "不升级就必须停在原来那一级"
            continue
        assert moved.hint_level is not None
        assert moved.hint_level in HINT_ESCALATION_CHAIN
        if start is not None:
            assert moved.hint_level.value >= start.value, "提示等级只进不退"


# ---------------------------------------------------------------- 别的一律不动


@pytest.mark.parametrize("strictness", ALL_STRICTNESS)
@pytest.mark.parametrize(
    "evaluation",
    [
        StudentResponseStatus.CORRECT,
        StudentResponseStatus.PARTIAL,
        StudentResponseStatus.INCORRECT,
        StudentResponseStatus.OFF_TOPIC,
        StudentResponseStatus.UNKNOWN,
        StudentResponseStatus.REQUEST_ANSWER,
        None,
    ],
)
def test_strictness_only_touches_the_stuck_branch(
    strictness: TeachingStrictness, evaluation: StudentResponseStatus | None
) -> None:
    machine = TeachingStateMachine()
    state = make_state(hint_level=HintLevel.L2_KNOWLEDGE, stuck_count=3, failed_attempts=1)

    baseline = machine.advance(state, evaluation, TeachingStrictness.STANDARD)
    other = machine.advance(state, evaluation, strictness)

    assert dataclasses.asdict(baseline) == dataclasses.asdict(other)


@pytest.mark.parametrize("strictness", ALL_STRICTNESS)
@pytest.mark.parametrize("failed_attempts", [0, 1, 2, 5])
def test_request_answer_threshold_is_the_same_in_every_band(
    strictness: TeachingStrictness, failed_attempts: int
) -> None:
    """「要答案」的门槛与严格程度无关：三档都守 V0.6.4 那条 failed_attempts >= 2。"""
    machine = TeachingStateMachine()
    moved = machine.advance(
        make_state(hint_level=HintLevel.L3_FIRST_STEP, failed_attempts=failed_attempts),
        StudentResponseStatus.REQUEST_ANSWER,
        strictness,
    )
    standard = machine.advance(
        make_state(hint_level=HintLevel.L3_FIRST_STEP, failed_attempts=failed_attempts),
        StudentResponseStatus.REQUEST_ANSWER,
        TeachingStrictness.STANDARD,
    )
    assert dataclasses.asdict(moved) == dataclasses.asdict(standard)


@pytest.mark.parametrize("strategy", PLAIN_STRATEGIES)
def test_strategies_without_hint_levels_are_unaffected(strategy: TeachingStrategy) -> None:
    """DIRECT / EXPLAIN 根本没有提示等级：三档都只能"原地不动"。"""
    machine = TeachingStateMachine()
    state = make_state(strategy=strategy, hint_level=None)
    for strictness in ALL_STRICTNESS:
        moved = machine.advance(state, StudentResponseStatus.STUCK, strictness)
        assert moved.hint_level is None
        assert moved.decision.reason_code == "stuck_no_hint_chain"
    assert strategy not in HINTED_STRATEGIES


# ---------------------------------------------------------------- 入参把关


def test_advancing_with_a_string_instead_of_a_member_raises() -> None:
    """传字符串不当"没配置"处理：静默回落会把配置错误伪装成教法变化。"""
    machine = TeachingStateMachine()
    with pytest.raises(InvalidTeachingStrictnessError):
        machine.advance(make_state(), StudentResponseStatus.STUCK, "STRICT")  # type: ignore[arg-type]


def test_cadence_is_frozen() -> None:
    """节奏表是值对象：不许被调用方改坏（状态机自称纯函数）。"""
    with pytest.raises(dataclasses.FrozenInstanceError):
        HINT_CADENCES[TeachingStrictness.STRICT].stuck_per_escalation = 9  # type: ignore[misc]
    assert isinstance(HintCadence(stuck_per_escalation=1, hint_steps_per_escalation=1), HintCadence)
