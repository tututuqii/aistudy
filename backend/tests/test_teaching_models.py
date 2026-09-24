"""教学决策契约（`app/teaching/models.py`）的不变量。

V0.6.1 的核心就是"非法组合进不来"：枚举外取值、`hint_level` 与 `strategy`
不匹配、`allow_final_answer` 不是布尔，都必须在 `build_decision()` 这里被挡住，
而不是流到后面的版本里变成一个说不清的行为。
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from app.teaching.errors import InvalidTeachingDecisionError
from app.teaching.models import MAX_REASON_CODE_CHARS, TeachingDecision, build_decision
from app.teaching.taxonomy import HINT_LEVELS, STRATEGIES, HintLevel, TeachingStrategy


def _decision(**overrides: object) -> TeachingDecision:
    payload: dict[str, object] = {
        "strategy": TeachingStrategy.GUIDED_PROBLEM_SOLVING,
        "hint_level": HintLevel.L1_DIRECTION,
        "allow_final_answer": False,
        "reason_code": "guided_initial",
    }
    payload.update(overrides)
    return build_decision(**payload)  # type: ignore[arg-type]


# ---------------------------------------------------------------- 正常构造


def test_direct_decision_carries_no_hint_level() -> None:
    """V0.6.6 的验收样例：苹果的英文是什么 → DIRECT，直接回答。"""
    decision = _decision(
        strategy=TeachingStrategy.DIRECT,
        hint_level=None,
        allow_final_answer=True,
        reason_code="fact_direct",
    )
    assert decision.strategy is TeachingStrategy.DIRECT
    assert decision.hint_level is None
    assert decision.allow_final_answer is True
    assert decision.reason_code == "fact_direct"


def test_guided_decision_uses_l1_without_final_answer() -> None:
    """V0.6.2 的默认决策：GUIDED_PROBLEM_SOLVING → L1，禁止最终答案。"""
    decision = _decision()
    assert decision.hint_level is HintLevel.L1_DIRECTION
    assert decision.allow_final_answer is False


def test_hint_level_defaults_to_none_when_omitted() -> None:
    decision = build_decision(
        strategy=TeachingStrategy.GENERAL, allow_final_answer=False, reason_code="chat"
    )
    assert decision.hint_level is None


def test_accepts_canonical_name_strings() -> None:
    """序列化输出是成员名，所以入参也必须能吃成员名（否则回环要额外转换）。"""
    decision = build_decision(
        strategy="GUIDED_PROBLEM_SOLVING",
        hint_level="L3_FIRST_STEP",
        allow_final_answer=False,
        reason_code="stuck_second_time",
    )
    assert decision.strategy is TeachingStrategy.GUIDED_PROBLEM_SOLVING
    assert decision.hint_level is HintLevel.L3_FIRST_STEP


@pytest.mark.parametrize("hint", HINT_LEVELS)
def test_every_hint_level_is_accepted_for_guided(hint: HintLevel) -> None:
    assert _decision(hint_level=hint).hint_level is hint


@pytest.mark.parametrize("strategy", STRATEGIES)
def test_none_hint_level_is_accepted_for_every_strategy(strategy: TeachingStrategy) -> None:
    assert _decision(strategy=strategy, hint_level=None).hint_level is None


# ---------------------------------------------------------------- 枚举校验


@pytest.mark.parametrize("value", ["BOGUS", "direct", "", None, 1, True, object()])
def test_arbitrary_strategy_is_rejected(value: object) -> None:
    with pytest.raises(InvalidTeachingDecisionError) as info:
        _decision(strategy=value)
    assert info.value.code == "invalid_teaching_decision"
    assert info.value.details["field"] == "strategy"


@pytest.mark.parametrize("value", ["L7", "l1_direction", "", 1, 1.0, True, [], object()])
def test_arbitrary_hint_level_is_rejected(value: object) -> None:
    """含裸整数：契约里 hint_level 是枚举，数值要走 `HintLevel.from_level()`。"""
    with pytest.raises(InvalidTeachingDecisionError) as info:
        _decision(hint_level=value)
    assert info.value.code == "invalid_teaching_decision"
    assert info.value.details["field"] == "hint_level"


# ---------------------------------------------------------------- 非法组合


@pytest.mark.parametrize(
    "strategy", [TeachingStrategy.DIRECT, TeachingStrategy.EXPLAIN]
)
@pytest.mark.parametrize("hint", HINT_LEVELS)
def test_hint_level_is_rejected_for_direct_answer_strategies(
    strategy: TeachingStrategy, hint: HintLevel
) -> None:
    """非法组合必须被拒绝，而不是被"自动纠正"成 None。"""
    with pytest.raises(InvalidTeachingDecisionError) as info:
        _decision(strategy=strategy, hint_level=hint)
    details = info.value.details
    assert details["field"] == "hint_level"
    assert details["reason"] == "hint_level 必须与 strategy 合法匹配"
    # 报错要能直接说明"这个策略允许什么"
    assert details["allowed"] == ["null"]


def test_illegal_combination_error_mentions_the_offending_values() -> None:
    with pytest.raises(InvalidTeachingDecisionError) as info:
        _decision(strategy=TeachingStrategy.DIRECT, hint_level=HintLevel.L6_FULL_SOLUTION)
    message = str(info.value)
    assert "DIRECT" in message
    assert "L6_FULL_SOLUTION" in message


# ------------------------------------------------------- allow_final_answer


@pytest.mark.parametrize("value", [True, False])
def test_allow_final_answer_accepts_both_booleans(value: bool) -> None:
    assert _decision(allow_final_answer=value).allow_final_answer is value


@pytest.mark.parametrize("value", ["true", "false", 1, 0, 1.0, 0.0, None, [], {}, object()])
def test_allow_final_answer_must_be_a_real_boolean(value: object) -> None:
    """`1` / `"true"` 都不接受——契约要的是布尔，不是"能当布尔用的东西"。"""
    with pytest.raises(InvalidTeachingDecisionError) as info:
        _decision(allow_final_answer=value)
    assert info.value.details["field"] == "allow_final_answer"
    assert info.value.details["allowed"] == ["true", "false"]


def test_allow_final_answer_is_not_coupled_to_hint_level() -> None:
    """V0.6.1 刻意不校验两者的搭配（那是 V0.6.4 状态机的策略）。

    所以 L1 + 允许最终答案在**类型层面**是合法的：本版本只保证它是布尔。
    """
    decision = _decision(
        hint_level=HintLevel.L1_DIRECTION,
        allow_final_answer=True,
        reason_code="request_answer_early",
    )
    assert decision.allow_final_answer is True
    assert decision.hint_level is HintLevel.L1_DIRECTION


# ---------------------------------------------------------------- reason_code


@pytest.mark.parametrize(
    "value",
    ["", "   ", "\t", None, 1, True, [], "has space", " leading", "trailing ", "a" * (MAX_REASON_CODE_CHARS + 1)],
)
def test_invalid_reason_code_is_rejected(value: object) -> None:
    with pytest.raises(InvalidTeachingDecisionError) as info:
        _decision(reason_code=value)
    assert info.value.details["field"] == "reason_code"


@pytest.mark.parametrize("value", ["a", "guided_initial", "L1.stuck", "A" * MAX_REASON_CODE_CHARS])
def test_valid_reason_code_is_accepted(value: str) -> None:
    assert _decision(reason_code=value).reason_code == value


# ---------------------------------------------------------------- 不可变


def test_decision_is_frozen() -> None:
    decision = _decision()
    with pytest.raises(dataclasses.FrozenInstanceError):
        decision.strategy = TeachingStrategy.GENERAL  # type: ignore[misc]


def test_decisions_with_the_same_content_are_equal_and_hashable() -> None:
    assert _decision() == _decision()
    assert len({_decision(), _decision()}) == 1
    assert _decision() != _decision(strategy=TeachingStrategy.GENERAL, hint_level=None)


# ---------------------------------------------------------------- 序列化


def test_to_dict_has_exactly_the_contract_fields() -> None:
    assert set(_decision().to_dict()) == {
        "strategy",
        "hint_level",
        "allow_final_answer",
        "reason_code",
    }


def test_to_dict_uses_stable_member_names() -> None:
    assert _decision().to_dict() == {
        "strategy": "GUIDED_PROBLEM_SOLVING",
        "hint_level": "L1_DIRECTION",
        "allow_final_answer": False,
        "reason_code": "guided_initial",
    }


def test_to_dict_keeps_hint_level_key_when_empty() -> None:
    payload = _decision(strategy=TeachingStrategy.DIRECT, hint_level=None).to_dict()
    assert "hint_level" in payload
    assert payload["hint_level"] is None


def test_to_dict_is_repeatable() -> None:
    decision = _decision()
    assert decision.to_dict() == decision.to_dict()


def test_to_dict_is_json_serializable() -> None:
    payload = json.dumps(_decision().to_dict(), ensure_ascii=False)
    assert json.loads(payload)["hint_level"] == "L1_DIRECTION"


def test_to_dict_round_trips_through_build_decision() -> None:
    for decision in (
        _decision(),
        _decision(strategy=TeachingStrategy.DIRECT, hint_level=None, allow_final_answer=True),
        _decision(hint_level=HintLevel.L6_FULL_SOLUTION, allow_final_answer=True),
    ):
        assert build_decision(**decision.to_dict()) == decision


# ---------------------------------------------------------------- 展示属性


def test_label_properties() -> None:
    decision = _decision()
    assert decision.strategy_label == "引导解题"
    assert decision.hint_level_label == "方向提示"
    assert decision.hint_level_number == 1


def test_label_properties_when_hint_level_is_empty() -> None:
    decision = _decision(strategy=TeachingStrategy.DIRECT, hint_level=None)
    assert decision.strategy_label == "直接回答"
    assert decision.hint_level_label is None
    assert decision.hint_level_number is None


# ---------------------------------------------------------------- 错误详情


def test_error_carries_origin_for_troubleshooting() -> None:
    with pytest.raises(InvalidTeachingDecisionError) as info:
        build_decision(
            strategy="BOGUS",
            hint_level=None,
            allow_final_answer=True,
            reason_code="x",
            origin="test_origin",
        )
    assert info.value.details["origin"] == "test_origin"


def test_error_defaults_origin_to_empty_string() -> None:
    with pytest.raises(InvalidTeachingDecisionError) as info:
        _decision(strategy="BOGUS")
    assert info.value.details["origin"] == ""


def test_error_lists_the_allowed_values() -> None:
    with pytest.raises(InvalidTeachingDecisionError) as info:
        _decision(strategy="BOGUS")
    assert info.value.details["allowed"] == [member.name for member in STRATEGIES]


def test_error_is_a_structured_app_error() -> None:
    """必须是结构化错误（带 code / 状态码），不能是裸 ValueError。"""
    with pytest.raises(InvalidTeachingDecisionError) as info:
        _decision(strategy="BOGUS")
    assert info.value.status_code == 500
    assert info.value.details["value"] == "BOGUS"
