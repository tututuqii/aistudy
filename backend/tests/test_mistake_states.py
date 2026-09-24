"""错题阶段与迁移规则的测试（V0.6.7）。

迁移表写成显式数据、`advance_stage()` 做成纯函数，就是为了能在这里
**逐格**钉住"哪一步能到哪一步"——尤其那两条刻意的回退
（识别失败退回等待上传、学生觉得识别不对可以换图重来）。
"""

from __future__ import annotations

import pytest

from app.mistake.errors import InvalidMistakeTransitionError
from app.mistake.states import (
    ALLOWED_MISTAKE_TRANSITIONS,
    MISTAKE_STAGE_LABELS,
    TERMINAL_MISTAKE_STAGES,
    MistakeStage,
    advance_stage,
    can_accept_image,
)

ALL_STAGES = list(MistakeStage)

#: 逐格写死的期望。改迁移表就必须改这里——"顺手放宽一条"过不了测试。
EXPECTED: dict[MistakeStage, set[MistakeStage]] = {
    MistakeStage.AWAITING_IMAGE: {MistakeStage.EXTRACTING, MistakeStage.ABANDONED},
    MistakeStage.EXTRACTING: {
        MistakeStage.AWAITING_CONFIRMATION,
        MistakeStage.AWAITING_IMAGE,
        MistakeStage.ABANDONED,
    },
    MistakeStage.AWAITING_CONFIRMATION: {
        MistakeStage.GUIDING,
        MistakeStage.EXTRACTING,
        MistakeStage.ABANDONED,
    },
    MistakeStage.ANALYZING: {MistakeStage.GUIDING, MistakeStage.ABANDONED},
    MistakeStage.GUIDING: {MistakeStage.SOLVED, MistakeStage.ABANDONED},
    MistakeStage.SOLVED: set(),
    MistakeStage.ABANDONED: set(),
}


def test_stage_set_is_exactly_the_seven_from_the_spec() -> None:
    assert [stage.name for stage in MistakeStage] == [
        "AWAITING_IMAGE",
        "EXTRACTING",
        "AWAITING_CONFIRMATION",
        "ANALYZING",
        "GUIDING",
        "SOLVED",
        "ABANDONED",
    ]


def test_every_stage_has_a_transition_row_and_a_label() -> None:
    """新增阶段却忘了补迁移表 / 中文名，会在这里立刻暴露。"""
    assert set(ALLOWED_MISTAKE_TRANSITIONS) == set(ALL_STAGES)
    assert set(MISTAKE_STAGE_LABELS) == set(ALL_STAGES)


@pytest.mark.parametrize("current", ALL_STAGES)
@pytest.mark.parametrize("target", ALL_STAGES)
def test_transition_table_matches_expectation(
    current: MistakeStage, target: MistakeStage
) -> None:
    allowed = target in EXPECTED[current]

    assert (target in ALLOWED_MISTAKE_TRANSITIONS[current]) is allowed
    if allowed:
        assert advance_stage(current, target) is target
    else:
        with pytest.raises(InvalidMistakeTransitionError) as excinfo:
            advance_stage(current, target)
        assert excinfo.value.status_code == 500
        assert excinfo.value.details["current"] == current.name
        assert excinfo.value.details["target"] == target.name


def test_no_self_transition_is_allowed() -> None:
    """原地迁移是"什么都没发生"的伪装，必须被拒——服务层曾因它踩过坑。"""
    for stage in ALL_STAGES:
        with pytest.raises(InvalidMistakeTransitionError):
            advance_stage(stage, stage)


def test_terminal_stages_have_no_way_out() -> None:
    assert TERMINAL_MISTAKE_STAGES == frozenset(
        {MistakeStage.SOLVED, MistakeStage.ABANDONED}
    )
    for stage in TERMINAL_MISTAKE_STAGES:
        assert ALLOWED_MISTAKE_TRANSITIONS[stage] == frozenset()


def test_failure_recovers_to_awaiting_image() -> None:
    """识别失败（模型不可用、结果非法、图里没题）必须退回等待上传，
    否则界面会永远停在"正在识别"，学生只能刷新页面。"""
    assert MistakeStage.AWAITING_IMAGE in ALLOWED_MISTAKE_TRANSITIONS[
        MistakeStage.EXTRACTING
    ]


def test_student_may_swap_the_image_without_abandoning() -> None:
    """识别得不对时可以换一张重来，不必先放弃这次分析。"""
    assert MistakeStage.EXTRACTING in ALLOWED_MISTAKE_TRANSITIONS[
        MistakeStage.AWAITING_CONFIRMATION
    ]


def test_confirming_is_the_only_way_into_guiding() -> None:
    """除了确认（以及不再使用的 ANALYZING），没有别的路能进引导。"""
    entries = {
        stage
        for stage, targets in ALLOWED_MISTAKE_TRANSITIONS.items()
        if MistakeStage.GUIDING in targets
    }

    assert entries == {MistakeStage.AWAITING_CONFIRMATION, MistakeStage.ANALYZING}


def test_guiding_cannot_go_back_to_confirmation() -> None:
    """确认过就不再回头：否则"当前这道题"会变得不确定。"""
    assert MistakeStage.AWAITING_CONFIRMATION not in ALLOWED_MISTAKE_TRANSITIONS[
        MistakeStage.GUIDING
    ]


@pytest.mark.parametrize(
    "value",
    ["GUIDING", None, 1, object()],
)
def test_advance_stage_rejects_non_enum_arguments(value: object) -> None:
    with pytest.raises(InvalidMistakeTransitionError):
        advance_stage(value, MistakeStage.GUIDING)  # type: ignore[arg-type]
    with pytest.raises(InvalidMistakeTransitionError):
        advance_stage(MistakeStage.AWAITING_IMAGE, value)  # type: ignore[arg-type]


def test_stage_is_a_plain_enum_so_unknown_names_fail_loudly() -> None:
    """从库里读出一个没见过的阶段必须响亮地炸，而不是静默变成某个默认值。"""
    assert MistakeStage["GUIDING"] is MistakeStage.GUIDING
    with pytest.raises(KeyError):
        MistakeStage["NOT_A_STAGE"]
    with pytest.raises(ValueError):
        MistakeStage("NOT_A_STAGE")


@pytest.mark.parametrize(
    "stage,expected",
    [
        (MistakeStage.AWAITING_IMAGE, True),
        (MistakeStage.EXTRACTING, False),
        # 学生觉得识别不对，可以换一张重来
        (MistakeStage.AWAITING_CONFIRMATION, True),
        (MistakeStage.GUIDING, False),
        (MistakeStage.SOLVED, False),
        (MistakeStage.ABANDONED, False),
    ],
)
def test_can_accept_image(stage: MistakeStage, expected: bool) -> None:
    assert can_accept_image(stage) is expected


@pytest.mark.parametrize("bad", ["AWAITING_IMAGE", None, 3])
def test_can_accept_image_rejects_non_enum(bad: object) -> None:
    assert can_accept_image(bad) is False  # type: ignore[arg-type]


def test_labels_are_chinese_and_non_empty() -> None:
    for label in MISTAKE_STAGE_LABELS.values():
        assert isinstance(label, str) and label.strip()
        assert label.isascii() is False
