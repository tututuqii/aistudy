"""错题工作流契约的测试（V0.6.7）。

`MistakeWorkflow` 是唯一允许构造的地方，所以"阶段是枚举外的值"、
"确认了却一道题都没识别到"、"选题下标越界"这类矛盾都要在这里被挡住，
而不是等到 UI 上表现成一个说不清的状态。
"""

from __future__ import annotations

import json

import pytest

from app.mistake.errors import (
    InvalidQuestionSelectionError,
    MistakeError,
)
from app.mistake.models import MistakeWorkflow, build_workflow
from app.mistake.states import MistakeStage
from app.vision.errors import InvalidExtractionError
from app.vision.images import ImageInfo
from app.vision.models import build_extracted_question, build_extraction_result


def an_image_info() -> ImageInfo:
    return ImageInfo(mime_type="image/png", extension=".png", byte_size=1234, width=40, height=30)


def an_extraction(count: int = 1):  # type: ignore[no-untyped-def]
    return build_extraction_result(
        [
            build_extracted_question(
                question_text=f"第{i + 1}题：1+1=?", confidence=0.9
            )
            for i in range(count)
        ]
    )


def build(**overrides: object) -> MistakeWorkflow:
    payload: dict[str, object] = {
        "id": "mis-1",
        "session_id": "ses-1",
        "created_at": "2026-09-23T10:00:00+08:00",
        "updated_at": "2026-09-23T10:00:00+08:00",
    }
    payload.update(overrides)
    return build_workflow(**payload)  # type: ignore[arg-type]


# --------------------------------------------------------------------- 基本构造


def test_minimal_workflow_defaults_to_awaiting_image() -> None:
    workflow = build()

    assert workflow.stage is MistakeStage.AWAITING_IMAGE
    assert workflow.stage_label == "等待上传图片"
    assert workflow.image_name is None
    assert workflow.image_info is None
    assert workflow.extraction is None
    assert workflow.selected_index is None
    assert workflow.confirmed is False
    assert workflow.last_error is None
    assert workflow.is_terminal is False


@pytest.mark.parametrize(
    "field", ["id", "session_id", "created_at", "updated_at"]
)
def test_blank_identifiers_rejected(field: str) -> None:
    with pytest.raises(MistakeError) as excinfo:
        build(**{field: "   "})

    assert excinfo.value.details["field"] == field


def test_stage_must_be_an_enum_member() -> None:
    with pytest.raises(MistakeError) as excinfo:
        build(stage="AWAITING_IMAGE")

    assert "stage" in excinfo.value.details


@pytest.mark.parametrize("stage", [MistakeStage.SOLVED, MistakeStage.ABANDONED])
def test_terminal_stages_are_recognised(stage: MistakeStage) -> None:
    assert build(stage=stage).is_terminal is True


# --------------------------------------------------------------------- 图片元信息


def test_image_name_and_info_must_travel_together() -> None:
    """只给一个就是"半个状态"：没法回答"这张图还在不在"。"""
    with pytest.raises(MistakeError) as excinfo:
        build(image_name="mis-1-abcd.png")

    assert excinfo.value.details["has_name"] is True
    assert excinfo.value.details["has_info"] is False

    with pytest.raises(MistakeError):
        build(image_info=an_image_info())


def test_image_info_type_is_checked() -> None:
    with pytest.raises(MistakeError):
        build(image_name="mis-1-abcd.png", image_info={"mime_type": "image/png"})


def test_image_name_must_not_be_blank() -> None:
    with pytest.raises(MistakeError):
        build(image_name="   ", image_info=an_image_info())


def test_image_pair_is_accepted() -> None:
    workflow = build(image_name="mis-1-abcd.png", image_info=an_image_info())

    assert workflow.image_name == "mis-1-abcd.png"
    assert workflow.image_info == an_image_info()


# --------------------------------------------------------------------- 识别结果


def test_extraction_must_be_a_validated_object() -> None:
    with pytest.raises(InvalidExtractionError):
        build(extraction={"questions": []})


def test_extraction_is_accepted_and_exposed() -> None:
    workflow = build(extraction=an_extraction(2))

    assert len(workflow.questions) == 2
    assert workflow.extraction is not None


def test_selected_question_is_none_until_index_is_set() -> None:
    workflow = build(extraction=an_extraction(2))

    assert workflow.selected_question is None


def test_selected_question_follows_the_index() -> None:
    workflow = build(extraction=an_extraction(3), selected_index=1)

    assert workflow.selected_question is not None
    assert workflow.selected_question.question_text == "第2题：1+1=?"


def test_index_must_be_a_real_int() -> None:
    """`True` 是 `int` 的子类，会被静默当成下标 1——必须挡。"""
    with pytest.raises(InvalidQuestionSelectionError) as excinfo:
        build(extraction=an_extraction(2), selected_index=True)

    assert excinfo.value.details["type"] == "bool"


def test_negative_index_rejected() -> None:
    with pytest.raises(InvalidQuestionSelectionError):
        build(selected_index=-1)


def test_out_of_range_index_rejected() -> None:
    with pytest.raises(InvalidQuestionSelectionError) as excinfo:
        build(extraction=an_extraction(2), selected_index=2)

    assert excinfo.value.details["questions"] == 2


def test_confirmed_must_be_a_real_bool() -> None:
    """`confirmed=1` 会被 `bool()` 静默接受，而它决定能不能进引导。"""
    with pytest.raises(MistakeError) as excinfo:
        build(confirmed=1)

    assert excinfo.value.details["field"] == "confirmed"


def test_last_error_is_trimmed_and_blank_becomes_none() -> None:
    assert build(last_error="  没认出题目  ").last_error == "没认出题目"
    assert build(last_error="   ").last_error is None


def test_last_error_type_is_checked() -> None:
    with pytest.raises(MistakeError):
        build(last_error=500)


# --------------------------------------------------------------------- 迁移辅助


def test_moved_to_only_replaces_fields() -> None:
    """对象层面的派生**不校验**迁移合法性——那是 `advance_stage()` 的职责。"""
    workflow = build()

    moved = workflow.moved_to(
        MistakeStage.EXTRACTING, updated_at="2026-09-23T11:00:00+08:00"
    )

    assert moved.stage is MistakeStage.EXTRACTING
    assert moved.updated_at == "2026-09-23T11:00:00+08:00"
    assert moved.created_at == workflow.created_at
    assert moved.id == workflow.id
    # 原对象不变（frozen）
    assert workflow.stage is MistakeStage.AWAITING_IMAGE


# --------------------------------------------------------------------- 序列化


def test_to_dict_hides_the_internal_file_name() -> None:
    """`image_name` 只用于删文件：对外暴露没有意义，还多一条路径线索。"""
    workflow = build(
        stage=MistakeStage.AWAITING_CONFIRMATION,
        image_name="mis-1-deadbeef.png",
        image_info=an_image_info(),
        extraction=an_extraction(1),
    )

    payload = workflow.to_dict()

    assert "image_name" not in payload
    assert "path" not in json.dumps(payload)
    assert payload["image"]["mime_type"] == "image/png"
    assert payload["image"]["byte_size"] == 1234


def test_to_dict_is_json_serialisable() -> None:
    payload = build(
        stage=MistakeStage.GUIDING,
        extraction=an_extraction(2),
        selected_index=1,
        confirmed=True,
    ).to_dict()

    text = json.dumps(payload, ensure_ascii=False)

    assert payload["stage"] == "GUIDING"
    assert payload["stage_label"] == "引导订正"
    assert payload["selected_question"]["question_text"] == "第2题：1+1=?"
    assert payload["confirmed"] is True
    assert "引导订正" in text


def test_to_dict_includes_the_whole_spec_structure() -> None:
    """spec 列的字段必须一个不少地出现在对外结构里。"""
    payload = build(
        stage=MistakeStage.AWAITING_CONFIRMATION, extraction=an_extraction(1)
    ).to_dict()

    question = payload["extraction"]["questions"][0]
    assert set(question) == {
        "question_text",
        "student_steps",
        "student_answer",
        "teacher_marks",
        "suspected_error_step",
        "error_type",
        "confidence",
    }
