"""`TeachingState` 契约与 `build_state()` 校验（V0.6.3）。

这一层测的是"能不能构造出边界外的状态"：

- 状态枚举必须完整且不接受任意字符串；
- `ACTIVE` 必须有策略——"正在教但不知道用什么策略"不是一种状态；
- `hint_level` 必须与 `strategy` 合法匹配，且不接受裸整数；
- 两个计数器必须是非负整数（`True` 不算）；
- 序列化稳定、键固定、可回环。

不依赖模型、不依赖网络、不依赖数据库。
"""

from __future__ import annotations

import dataclasses

import pytest

from app.teaching import (
    INACTIVE_TEACHING_STATUSES,
    TEACHING_STATUSES,
    HintLevel,
    InvalidTeachingStateError,
    TeachingState,
    TeachingStateStatus,
    TeachingStrategy,
    build_state,
)

UPDATED_AT = "2026-09-23T12:00:00.000+00:00"


def make_state(**overrides: object) -> TeachingState:
    payload: dict[str, object] = {
        "session_id": "ses-1f0c8b",
        "status": "ACTIVE",
        "strategy": "GUIDED_PROBLEM_SOLVING",
        "updated_at": UPDATED_AT,
    }
    payload.update(overrides)
    return build_state(**payload)


# ------------------------------------------------------------------ 状态枚举


def test_status_enum_is_exactly_the_four_fixed_values() -> None:
    assert [member.name for member in TEACHING_STATUSES] == [
        "IDLE",
        "ACTIVE",
        "SOLVED",
        "ABANDONED",
    ]
    assert [member.name for member in TeachingStateStatus] == [
        "IDLE",
        "ACTIVE",
        "SOLVED",
        "ABANDONED",
    ]


def test_status_member_name_equals_value() -> None:
    for member in TeachingStateStatus:
        assert member.value == member.name


def test_status_rejects_arbitrary_strings() -> None:
    for bogus in ("BOGUS", "active", "Active", "已完成", "", " IDLE"):
        with pytest.raises(InvalidTeachingStateError) as excinfo:
            build_state(
                session_id="ses-1",
                status=bogus,
                strategy="DIRECT",
                updated_at=UPDATED_AT,
            )
        assert excinfo.value.details["field"] == "status"


def test_status_accepts_member_and_canonical_name() -> None:
    by_name = make_state(status="SOLVED")
    by_member = make_state(status=TeachingStateStatus.SOLVED)
    assert by_name.status is TeachingStateStatus.SOLVED
    assert by_member.to_dict() == by_name.to_dict()


def test_only_active_status_is_not_inactive() -> None:
    assert TeachingStateStatus.ACTIVE not in INACTIVE_TEACHING_STATUSES
    assert set(INACTIVE_TEACHING_STATUSES) | {TeachingStateStatus.ACTIVE} == set(
        TEACHING_STATUSES
    )


# ------------------------------------------------------------------ ACTIVE 与策略


def test_active_state_requires_a_strategy() -> None:
    """正在进行的教学状态不能没有教学策略。"""
    with pytest.raises(InvalidTeachingStateError) as excinfo:
        build_state(
            session_id="ses-1",
            status="ACTIVE",
            strategy=None,
            updated_at=UPDATED_AT,
        )
    assert excinfo.value.details["field"] == "strategy"
    assert excinfo.value.details["reason"] == "正在进行的教学状态不能没有教学策略"


@pytest.mark.parametrize("status", ["IDLE", "SOLVED", "ABANDONED"])
def test_inactive_states_may_have_no_strategy(status: str) -> None:
    state = make_state(status=status, strategy=None)
    assert state.strategy is None
    assert state.strategy_label is None
    assert state.is_active is False


def test_strategy_rejects_arbitrary_strings() -> None:
    with pytest.raises(InvalidTeachingStateError) as excinfo:
        make_state(strategy="HOMEWORK_MODE")
    assert excinfo.value.details["field"] == "strategy"
    assert "GUIDED_PROBLEM_SOLVING" in excinfo.value.details["allowed"]


# ------------------------------------------------------------------ 提示等级


def test_hint_level_must_match_strategy() -> None:
    """`DIRECT` 就是"直接给内容"，不该再挂一个提示等级（与 V0.6.1 同一张表）。"""
    with pytest.raises(InvalidTeachingStateError) as excinfo:
        build_state(
            session_id="ses-1",
            status="ACTIVE",
            strategy="DIRECT",
            hint_level="L1_DIRECTION",
            updated_at=UPDATED_AT,
        )
    assert excinfo.value.details["field"] == "hint_level"
    assert excinfo.value.details["allowed"] == ["null"]


def test_hint_level_requires_a_strategy() -> None:
    """没有策略就无法判断提示等级是否合法，所以直接拒绝。"""
    with pytest.raises(InvalidTeachingStateError) as excinfo:
        build_state(
            session_id="ses-1",
            status="IDLE",
            strategy=None,
            hint_level="L2_KNOWLEDGE",
            updated_at=UPDATED_AT,
        )
    assert excinfo.value.details["field"] == "hint_level"
    assert excinfo.value.details["reason"] == "没有策略就无法判断提示等级是否合法"


def test_hint_level_rejects_bare_int() -> None:
    """与 `build_decision` 一致：数值请走 `HintLevel.from_level()`。"""
    with pytest.raises(InvalidTeachingStateError):
        make_state(hint_level=1)


def test_hint_level_accepts_member_and_name() -> None:
    by_name = make_state(hint_level="L3_FIRST_STEP")
    by_member = make_state(hint_level=HintLevel.L3_FIRST_STEP)
    assert by_name.hint_level is HintLevel.L3_FIRST_STEP
    assert by_member.to_dict() == by_name.to_dict()
    assert by_name.hint_level_number == 3
    assert by_name.hint_level_label == "第一步提示"


def test_hint_level_none_is_always_allowed() -> None:
    for strategy in TeachingStrategy:
        status = "ACTIVE"
        state = make_state(status=status, strategy=strategy.name, hint_level=None)
        assert state.hint_level is None
        assert state.hint_level_number is None


# ------------------------------------------------------------------ 计数器


@pytest.mark.parametrize("field", ["failed_attempts", "stuck_count"])
def test_counters_must_be_non_negative_ints(field: str) -> None:
    assert getattr(make_state(**{field: 0}), field) == 0
    assert getattr(make_state(**{field: 3}), field) == 3
    for bad in (-1, "2", 1.0, None):
        with pytest.raises(InvalidTeachingStateError) as excinfo:
            make_state(**{field: bad})
        assert excinfo.value.details["field"] == field


@pytest.mark.parametrize("field", ["failed_attempts", "stuck_count"])
@pytest.mark.parametrize("bad", [True, False])
def test_counters_reject_booleans(field: str, bad: bool) -> None:
    """`isinstance(True, int)` 为真，不单独挡就会静默变成 1 / 0。"""
    with pytest.raises(InvalidTeachingStateError):
        make_state(**{field: bad})


def test_counters_default_to_zero() -> None:
    state = make_state()
    assert state.failed_attempts == 0
    assert state.stuck_count == 0


# ------------------------------------------------------------------ 锚点消息


def test_anchor_message_id_accepts_positive_int_or_none() -> None:
    assert make_state(anchor_message_id=None).anchor_message_id is None
    assert make_state(anchor_message_id=42).anchor_message_id == 42


@pytest.mark.parametrize("bad", [0, -1, "42", 1.5, True])
def test_anchor_message_id_rejects_everything_else(bad: object) -> None:
    with pytest.raises(InvalidTeachingStateError) as excinfo:
        make_state(anchor_message_id=bad)
    assert excinfo.value.details["field"] == "anchor_message_id"


# ------------------------------------------------------------------ 其他字段


def test_last_evaluation_is_optional_and_form_checked() -> None:
    assert make_state(last_evaluation=None).last_evaluation is None
    assert make_state(last_evaluation="PARTIAL").last_evaluation == "PARTIAL"
    for bad in ("", "   ", 1, ["CORRECT"]):
        with pytest.raises(InvalidTeachingStateError) as excinfo:
            make_state(last_evaluation=bad)
        assert excinfo.value.details["field"] == "last_evaluation"


def test_last_evaluation_length_is_bounded() -> None:
    """上限是"码"的长度，不是句子的长度。"""
    make_state(last_evaluation="C" * 64)
    with pytest.raises(InvalidTeachingStateError):
        make_state(last_evaluation="C" * 65)


def test_last_evaluation_does_not_pin_the_value_domain() -> None:
    """取值域属 V0.6.4——本版本只校验形态，不钉死取值。"""
    assert make_state(last_evaluation="SOME_FUTURE_STATE").last_evaluation == (
        "SOME_FUTURE_STATE"
    )


@pytest.mark.parametrize("bad", ["", "   ", None, 1])
def test_updated_at_must_be_a_non_empty_string(bad: object) -> None:
    with pytest.raises(InvalidTeachingStateError) as excinfo:
        make_state(updated_at=bad)
    assert excinfo.value.details["field"] == "updated_at"


@pytest.mark.parametrize("bad", ["", "   ", None, 1])
def test_session_id_must_be_a_non_empty_string(bad: object) -> None:
    with pytest.raises(InvalidTeachingStateError) as excinfo:
        make_state(session_id=bad)
    assert excinfo.value.details["field"] == "session_id"


def test_session_id_rejects_surrounding_whitespace() -> None:
    with pytest.raises(InvalidTeachingStateError):
        make_state(session_id=" ses-1 ")


# ------------------------------------------------------------------ 序列化


def test_to_dict_has_exactly_the_nine_contract_keys() -> None:
    payload = make_state().to_dict()
    assert list(payload) == [
        "session_id",
        "status",
        "strategy",
        "anchor_message_id",
        "hint_level",
        "failed_attempts",
        "stuck_count",
        "last_evaluation",
        "updated_at",
    ]


def test_to_dict_uses_member_names_not_labels_or_numbers() -> None:
    payload = make_state(
        status="ACTIVE",
        strategy="GUIDED_PROBLEM_SOLVING",
        hint_level="L1_DIRECTION",
        anchor_message_id=7,
    ).to_dict()
    assert payload["status"] == "ACTIVE"
    assert payload["strategy"] == "GUIDED_PROBLEM_SOLVING"
    assert payload["hint_level"] == "L1_DIRECTION"
    assert payload["anchor_message_id"] == 7
    assert "引导解题" not in str(payload)
    assert "进行中" not in str(payload)


def test_to_dict_keeps_null_keys_instead_of_dropping_them() -> None:
    payload = make_state(status="IDLE", strategy=None).to_dict()
    assert payload["strategy"] is None
    assert payload["hint_level"] is None
    assert payload["anchor_message_id"] is None
    assert payload["last_evaluation"] is None


def test_to_dict_round_trips() -> None:
    original = make_state(
        status="ACTIVE",
        strategy="GUIDED_PROBLEM_SOLVING",
        hint_level="L1_DIRECTION",
        anchor_message_id=11,
        failed_attempts=2,
        stuck_count=1,
        last_evaluation="STUCK",
    )
    assert build_state(**original.to_dict()) == original


def test_serialization_is_stable() -> None:
    state = make_state(hint_level="L5_DETAILED_GUIDANCE", failed_attempts=2)
    first = state.to_dict()
    second = build_state(**first).to_dict()
    third = build_state(**second).to_dict()
    assert first == second == third


# ------------------------------------------------------------------ 不可变与错误结构


def test_state_is_frozen_and_hashable() -> None:
    state = make_state()
    with pytest.raises(dataclasses.FrozenInstanceError):
        state.status = TeachingStateStatus.IDLE  # type: ignore[misc]
    assert len({state, make_state()}) == 1


def test_error_carries_structured_details() -> None:
    with pytest.raises(InvalidTeachingStateError) as excinfo:
        make_state(status="BOGUS")
    error = excinfo.value
    assert error.code == "invalid_teaching_state"
    assert error.status_code == 500
    assert error.details["allowed"] == ["IDLE", "ACTIVE", "SOLVED", "ABANDONED"]
    assert error.details["value"] == "BOGUS"
    assert error.details["origin"] == ""


def test_origin_is_recorded_but_does_not_affect_the_value() -> None:
    state = build_state(
        session_id="ses-1",
        status="IDLE",
        updated_at=UPDATED_AT,
        origin="unit-test",
    )
    assert state.status is TeachingStateStatus.IDLE


def test_error_value_is_type_name_for_complex_objects() -> None:
    """错误里不放整块对象，只放类型名——避免把无关内容带进日志。"""
    with pytest.raises(InvalidTeachingStateError) as excinfo:
        make_state(session_id=object())
    assert excinfo.value.details["value"] == "object"
