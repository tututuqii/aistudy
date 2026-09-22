"""分类词表（`app/classifier/taxonomy.py`）的不变量。

这一层看起来"没什么可测"，但 V0.5 的类别是被四处共用的（提示词、校验、
规则表、测试集），一旦有人在某处多写一个类别或少写一个，就会静默跑偏。
这里的用例就是防这件事。
"""

from __future__ import annotations

import pytest

from app.classifier.model import CLASSIFIER_SYSTEM_PROMPT
from app.classifier.taxonomy import (
    DIFFICULTIES,
    DIFFICULTY_LABELS,
    DIFFICULTY_UNKNOWN,
    GUIDANCE_TYPES,
    QUESTION_TYPE_LABELS,
    QUESTION_TYPES,
    SUBJECT_LABELS,
    SUBJECTS,
    difficulty_label,
    is_difficulty,
    is_question_type,
    is_subject,
    needs_guidance_for,
    question_type_label,
    subject_label,
)

#: V0.5 提示词里写死的两份枚举，与 00_GLOBAL / V0.5 的规定逐字一致。
#: 用字面量再写一遍是有意的：**如果实现里悄悄改了词表，这条会失败**。
EXPECTED_SUBJECTS = (
    "math",
    "chinese",
    "english",
    "physics",
    "chemistry",
    "biology",
    "history",
    "geography",
    "general",
)
EXPECTED_QUESTION_TYPES = (
    "fact",
    "concept",
    "problem_solving",
    "homework",
    "translation",
    "writing",
    "writing_review",
    "mistake_analysis",
    "review",
    "practice",
    "chat",
    "other",
)


def test_subjects_match_the_spec_exactly() -> None:
    assert SUBJECTS == EXPECTED_SUBJECTS


def test_question_types_match_the_spec_exactly() -> None:
    assert QUESTION_TYPES == EXPECTED_QUESTION_TYPES


def test_difficulties_are_unique_and_have_unknown() -> None:
    assert len(set(DIFFICULTIES)) == len(DIFFICULTIES)
    assert DIFFICULTY_UNKNOWN in DIFFICULTIES


@pytest.mark.parametrize(
    ("labels", "values"),
    [
        (SUBJECT_LABELS, SUBJECTS),
        (QUESTION_TYPE_LABELS, QUESTION_TYPES),
        (DIFFICULTY_LABELS, DIFFICULTIES),
    ],
)
def test_every_enum_value_has_a_label(labels: dict[str, str], values: tuple[str, ...]) -> None:
    """中文名必须覆盖全部枚举取值，否则前端/响应里会冒出英文占位。"""
    assert set(labels) == set(values)
    assert all(label.strip() for label in labels.values())


def test_guidance_types_are_registered_question_types() -> None:
    assert GUIDANCE_TYPES, "至少要有一个需要引导的类型"
    assert GUIDANCE_TYPES <= set(QUESTION_TYPES)


@pytest.mark.parametrize("question_type", QUESTION_TYPES)
def test_needs_guidance_is_derived_from_the_table(question_type: str) -> None:
    """`needs_guidance` 只能由类型表推导，不允许各处自己解释。"""
    assert needs_guidance_for(question_type) is (question_type in GUIDANCE_TYPES)


def test_fact_and_concept_do_not_need_guidance() -> None:
    """问事实与问原理，直接回答不会剥夺学生思考——这是产品判断，钉住它。"""
    assert needs_guidance_for("fact") is False
    assert needs_guidance_for("concept") is False
    assert needs_guidance_for("translation") is False


def test_solving_and_mistake_types_need_guidance() -> None:
    assert needs_guidance_for("problem_solving") is True
    assert needs_guidance_for("homework") is True
    assert needs_guidance_for("mistake_analysis") is True


def test_label_helpers_fall_back_instead_of_raising() -> None:
    """展示用的中文名遇到未知取值要兜底，不能把接口搞崩。"""
    assert subject_label("不存在的科目") == SUBJECT_LABELS["general"]
    assert question_type_label("不存在的类型") == QUESTION_TYPE_LABELS["other"]
    assert difficulty_label("不存在的难度") == DIFFICULTY_LABELS[DIFFICULTY_UNKNOWN]


def test_type_predicates() -> None:
    assert is_subject("math") is True
    assert is_subject("sports") is False
    assert is_subject(None) is False
    assert is_question_type("problem_solving") is True
    assert is_question_type("math_homework") is False
    assert is_difficulty("elementary") is True
    assert is_difficulty("college") is False


@pytest.mark.parametrize("value", EXPECTED_SUBJECTS)
def test_prompt_mentions_every_subject(value: str) -> None:
    """提示词里的枚举是从词表拼出来的；这条守着"别再手抄一份"。"""
    assert value in CLASSIFIER_SYSTEM_PROMPT


@pytest.mark.parametrize("value", EXPECTED_QUESTION_TYPES)
def test_prompt_mentions_every_question_type(value: str) -> None:
    assert value in CLASSIFIER_SYSTEM_PROMPT


@pytest.mark.parametrize("value", DIFFICULTIES)
def test_prompt_mentions_every_difficulty(value: str) -> None:
    assert value in CLASSIFIER_SYSTEM_PROMPT


def test_prompt_forbids_inventing_categories() -> None:
    """提示词必须明说"不得自造"，否则模型很容易回一个 math_homework 之类。"""
    assert "不得自造" in CLASSIFIER_SYSTEM_PROMPT
    assert "只输出一个 JSON 对象" in CLASSIFIER_SYSTEM_PROMPT
