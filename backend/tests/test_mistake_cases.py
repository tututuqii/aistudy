"""人工图片测试集的自洽性检查（V0.6.7）。

spec 要求"准备独立人工图片测试集，至少包括印刷题、清晰手写步骤、多题页面、
模糊图片和错误批改痕迹"。这套数据是给**人工核对与真实模型评估**用的
（V0.6.8 会再拿它做回归），自动测试**不调模型**——
这里只保证数据集本身自洽：五类齐全、图片真的在、图片真的是合法图片、
预期结果能通过识别结果契约构造出来。

否则到了人工验收那天才发现"图少了一张 / 预期字段拼错了"，就要返工。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.vision.images import inspect_image
from app.vision.models import build_extracted_question

DATA_DIR = Path(__file__).resolve().parent / "data"
MANIFEST = DATA_DIR / "mistake_images.json"
IMAGE_DIR = DATA_DIR / "mistake_images"

#: spec 点名的五类，一类都不能少
REQUIRED_CATEGORIES = {"印刷题", "清晰手写步骤", "多题页面", "模糊图片", "错误批改痕迹"}


@pytest.fixture(scope="module")
def cases() -> list[dict[str, object]]:
    assert MANIFEST.is_file(), "mistake_images.json 不见了，测试集说明需要重新生成"
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert isinstance(data, list) and data, "测试集清单是空的"
    return data  # type: ignore[no-return-value]


def test_the_five_required_categories_are_all_present(cases: list[dict[str, object]]) -> None:
    categories = {str(case["category"]) for case in cases}

    assert REQUIRED_CATEGORIES <= categories


def test_every_case_has_a_description_and_expectation(
    cases: list[dict[str, object]],
) -> None:
    for case in cases:
        assert str(case.get("case_id", "")).strip(), case
        assert str(case.get("situation", "")).strip(), "每个用例都要说明它模拟什么场景"
        assert isinstance(case.get("expectation"), dict), case
        # 验收要能对照着看：expectation 里至少要有一条可核对的断言
        assert len(case["expectation"]) >= 2, case


def test_every_image_exists_and_is_a_real_allowed_image(
    cases: list[dict[str, object]],
) -> None:
    for case in cases:
        path = IMAGE_DIR / str(case["image"])
        assert path.is_file(), f"{case['image']} 缺失"
        info = inspect_image(path.read_bytes(), filename=path.name)

        assert info.mime_type == "image/png"
        # 作业照片的最小可读尺寸：太小模型根本看不清
        assert info.width is not None and info.width >= 400
        assert info.height is not None and info.height >= 400


def test_images_are_unique_across_cases(cases: list[dict[str, object]]) -> None:
    images = [str(case["image"]) for case in cases]

    assert len(images) == len(set(images))


def test_expectations_can_be_built_through_the_contract(
    cases: list[dict[str, object]],
) -> None:
    """预期里的文本片段必须是"能出现在识别结果里"的形状——
    顺手用契约构造器走一遍，把拼写/类型错误挡在提交之前。"""
    for case in cases:
        expectation = case["expectation"]
        for key in ("question_text_contains", "student_steps_contains"):
            if key in expectation:
                value = expectation[key]
                items = value if isinstance(value, list) else [value]
                for text in items:
                    build_extracted_question(question_text=str(text))
        if "student_answer_contains_any" in expectation:
            for text in expectation["student_answer_contains_any"]:  # type: ignore[union-attr]
                build_extracted_question(question_text="自检", student_answer=str(text))
        if "suspected_error_step_contains" in expectation:
            build_extracted_question(
                question_text="自检",
                suspected_error_step=str(expectation["suspected_error_step_contains"]),
            )
        if "error_type_suggests" in expectation:
            build_extracted_question(
                question_text="自检", error_type=str(expectation["error_type_suggests"])
            )


def test_question_count_bounds_are_sane(cases: list[dict[str, object]]) -> None:
    for case in cases:
        expectation = case["expectation"]
        low = expectation.get("questions_min")
        high = expectation.get("questions_max")
        if low is not None and high is not None:
            assert int(low) <= int(high), case  # type: ignore[arg-type]
            assert int(low) >= 0, case  # type: ignore[arg-type]


def test_multi_question_case_demands_manual_selection(
    cases: list[dict[str, object]],
) -> None:
    """spec："一张图含多道题时，让学生选择其中一道，不自动连续讲解"——
    多题用例必须显式声明 `must_not_auto_select`。"""
    multi = [
        case
        for case in cases
        if str(case["category"]) == "多题页面"
    ]
    assert multi, "缺少多题页面用例"
    for case in multi:
        assert case["expectation"].get("must_not_auto_select") is True, case


def test_blurry_case_allows_an_honest_empty_result(
    cases: list[dict[str, object]],
) -> None:
    """模糊图的预期必须是"允许识别不出"，而不是硬性要求认出全部内容。"""
    blurry = [
        case for case in cases if str(case["category"]) == "模糊图片"
    ]
    assert blurry
    for case in blurry:
        expectation = case["expectation"]
        assert int(expectation.get("questions_min", 1)) == 0  # type: ignore[arg-type]
        assert "empty_result" in expectation.get("acceptable_outcomes", [])


def test_marked_case_expects_teacher_marks_to_be_picked_up(
    cases: list[dict[str, object]],
) -> None:
    marked = [
        case for case in cases if str(case["category"]) == "错误批改痕迹"
    ]
    assert marked
    for case in marked:
        assert case["expectation"].get("teacher_marks_nonempty") is True, case
