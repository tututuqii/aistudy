"""识别结果契约的测试（V0.6.7）。

模型输出是不可信输入：字段可能缺、类型可能错、`confidence` 可能写成 `"高"`。
这里把"什么样的上游输出会被挡在契约外"逐条钉住。

对应 spec 的结构要求：
`questions[] / question_text / student_steps[] / student_answer /
teacher_marks[] / suspected_error_step / error_type / confidence`
"""

from __future__ import annotations

import pytest

from app.vision.errors import InvalidExtractionError
from app.vision.models import (
    DEFAULT_LOW_CONFIDENCE_THRESHOLD,
    MAX_LIST_ITEMS,
    MAX_QUESTIONS,
    ExtractedQuestion,
    build_extracted_question,
    build_extraction_result,
)

# --------------------------------------------------------------------- 单题


def test_full_question_is_built() -> None:
    question = build_extracted_question(
        question_text="  3x + 5 = 20  ",
        student_steps=["3x = 20 + 5", "3x = 25", "x = 25/3"],
        student_answer="x = 8.3",
        teacher_marks=["第一个等号处打叉"],
        suspected_error_step="3x = 20 + 5",
        error_type="移项错误",
        confidence=0.42,
    )

    assert question.question_text == "3x + 5 = 20"  # 首尾空白被清掉
    assert question.student_steps == ("3x = 20 + 5", "3x = 25", "x = 25/3")
    assert question.student_answer == "x = 8.3"
    assert question.teacher_marks == ("第一个等号处打叉",)
    assert question.suspected_error_step == "3x = 20 + 5"
    assert question.error_type == "移项错误"
    assert question.confidence == pytest.approx(0.42)


def test_optional_fields_may_be_empty() -> None:
    """学生没写答案、整题做对（看不出错误）都是正常情况，不能当成错误。"""
    question = build_extracted_question(question_text="1 + 1 = ?")

    assert question.student_answer == ""
    assert question.suspected_error_step == ""
    assert question.error_type == ""
    assert question.student_steps == ()
    assert question.has_suspected_error is False


def test_has_suspected_error_is_true_when_either_field_is_given() -> None:
    assert build_extracted_question(
        question_text="1+1", error_type="计算错误"
    ).has_suspected_error
    assert build_extracted_question(
        question_text="1+1", suspected_error_step="1+1=3"
    ).has_suspected_error


@pytest.mark.parametrize("bad", ["", "   ", None, 123, ["题干"]])
def test_invalid_question_text_rejected(bad: object) -> None:
    with pytest.raises(InvalidExtractionError) as excinfo:
        build_extracted_question(question_text=bad)

    assert excinfo.value.status_code == 500  # 上游给了约定外的东西 = 内部契约被破坏


def test_bool_confidence_is_rejected() -> None:
    """`confidence: true` 会被 `isinstance(True, int)` 放行成 1.0——
    那会让"低置信度提示"永远不出现，比识别错了更危险。必须挡。"""
    with pytest.raises(InvalidExtractionError) as excinfo:
        build_extracted_question(question_text="1+1", confidence=True)

    assert excinfo.value.details["type"] == "bool"


@pytest.mark.parametrize("bad", ["高", None, [], {}])
def test_non_numeric_confidence_rejected(bad: object) -> None:
    with pytest.raises(InvalidExtractionError):
        build_extracted_question(question_text="1+1", confidence=bad)


@pytest.mark.parametrize("bad", [-0.01, 1.01, 2, -1])
def test_out_of_range_confidence_rejected(bad: float) -> None:
    with pytest.raises(InvalidExtractionError) as excinfo:
        build_extracted_question(question_text="1+1", confidence=bad)

    assert excinfo.value.details["field"] == "confidence"


@pytest.mark.parametrize("ok", [0, 0.0, 0.5, 1, 1.0])
def test_boundary_confidence_accepted(ok: float) -> None:
    assert build_extracted_question(
        question_text="1+1", confidence=ok
    ).confidence == pytest.approx(ok)


def test_single_string_step_is_treated_as_one_item_list() -> None:
    """有的模型会把单元素数组写成裸字符串，这是可容忍的等价写法。"""
    question = build_extracted_question(
        question_text="1+1", student_steps="只有一步"
    )

    assert question.student_steps == ("只有一步",)


def test_blank_entries_in_step_list_are_dropped() -> None:
    """模型爱在数组里塞空行——这不该让整次识别失败。"""
    question = build_extracted_question(
        question_text="1+1", student_steps=["第一步", "   ", "", "第二步"]
    )

    assert question.student_steps == ("第一步", "第二步")


def test_step_list_non_string_element_rejected() -> None:
    with pytest.raises(InvalidExtractionError) as excinfo:
        build_extracted_question(question_text="1+1", student_steps=["第一步", 2])

    assert excinfo.value.details["field"] == "student_steps"


def test_step_list_wrong_shape_rejected() -> None:
    with pytest.raises(InvalidExtractionError):
        build_extracted_question(question_text="1+1", student_steps={"a": 1})


def test_step_list_is_truncated_at_the_limit() -> None:
    """防跑偏输出把上下文撑爆：超限截断，不报错。"""
    question = build_extracted_question(
        question_text="1+1", student_steps=[f"第{i}步" for i in range(MAX_LIST_ITEMS + 20)]
    )

    assert len(question.student_steps) == MAX_LIST_ITEMS


def test_teacher_marks_are_optional_and_cleaned() -> None:
    question = build_extracted_question(question_text="1+1", teacher_marks=["红叉", "  "])

    assert question.teacher_marks == ("红叉",)


def test_to_dict_uses_plain_structures() -> None:
    """序列化必须是可 `json.dumps` 的普通结构（要落库）。"""
    import json

    payload = build_extracted_question(
        question_text="1+1", student_steps=["一步"]
    ).to_dict()

    json.dumps(payload, ensure_ascii=False)
    assert payload["student_steps"] == ["一步"]
    assert payload["confidence"] == 0.0
    assert set(payload) == {
        "question_text",
        "student_steps",
        "student_answer",
        "teacher_marks",
        "suspected_error_step",
        "error_type",
        "confidence",
    }


# --------------------------------------------------------------------- 整次结果


def test_empty_question_list_is_a_valid_result() -> None:
    """"图里没题"是诚实的观察，不是错误——在契约层放行，由工作流层给明确状态。"""
    result = build_extraction_result([])

    assert result.is_empty is True
    assert result.questions == ()
    assert result.low_confidence_indexes == ()


def test_result_rejects_unvalidated_members() -> None:
    """组装入口只收已校验对象：原始 dict 必须被挡，不能顺手替它构造。"""
    with pytest.raises(InvalidExtractionError) as excinfo:
        build_extraction_result([{"question_text": "1+1"}])  # type: ignore[list-item]

    assert excinfo.value.details["type"] == "dict"


@pytest.mark.parametrize("bad", ["not a list", b"bytes", None, 5])
def test_result_rejects_non_list_questions(bad: object) -> None:
    with pytest.raises(InvalidExtractionError):
        build_extraction_result(bad)


def test_result_truncates_at_max_questions() -> None:
    questions = [
        build_extracted_question(question_text=f"第{i}题") for i in range(MAX_QUESTIONS + 5)
    ]

    result = build_extraction_result(questions)

    assert len(result.questions) == MAX_QUESTIONS


def test_low_confidence_indexes_mark_only_low_ones() -> None:
    questions = [
        build_extracted_question(question_text="A", confidence=0.95),
        build_extracted_question(question_text="B", confidence=0.4),
        build_extracted_question(question_text="C", confidence=0.59),
        build_extracted_question(question_text="D", confidence=0.6),
    ]

    result = build_extraction_result(questions)

    # 0.6 是阈值本身，不算"低"；严格小于才提示
    assert result.low_confidence_indexes == (1, 2)


def test_threshold_is_honoured_from_construction() -> None:
    questions = [build_extracted_question(question_text="A", confidence=0.8)]

    result = build_extraction_result(questions, low_confidence_threshold=0.9)

    assert result.low_confidence_indexes == (0,)


def test_default_threshold_is_exposed() -> None:
    assert build_extraction_result([]).low_confidence_threshold == pytest.approx(
        DEFAULT_LOW_CONFIDENCE_THRESHOLD
    )


def test_bool_threshold_rejected() -> None:
    with pytest.raises(InvalidExtractionError):
        build_extraction_result([], low_confidence_threshold=True)


@pytest.mark.parametrize("bad", ["", "   ", None, 7])
def test_empty_source_rejected(bad: object) -> None:
    with pytest.raises(InvalidExtractionError):
        build_extraction_result([], source=bad)


def test_result_to_dict_matches_the_api_contract() -> None:
    result = build_extraction_result(
        [build_extracted_question(question_text="1+1", confidence=0.2)],
        source="manual_correction",
    )

    payload = result.to_dict()

    assert payload["source"] == "manual_correction"
    assert payload["low_confidence_indexes"] == [0]
    assert payload["questions"][0]["question_text"] == "1+1"


def test_questions_are_frozen_tuples() -> None:
    """契约对象不可变：下游想改只能重新构造，不能就地改。"""
    question = build_extracted_question(question_text="1+1")

    assert isinstance(question, ExtractedQuestion)
    with pytest.raises(Exception):
        question.question_text = "改一下"  # type: ignore[misc]
