"""学习事件的契约测试（V0.9）。

事件的构造只有一条路（`build_learning_event`），这里把它的校验规则与
"缺失值 / 未知类型怎么处理"逐条钉住——这正是 spec 里
"对缺失知识点或未知事件类型有明确处理"的可测形式。
"""

from __future__ import annotations

import pytest

from app.db.repository import LearningEventRecord
from app.profile import taxonomy
from app.profile.models import build_learning_event
from app.profile.taxonomy import (
    HINT_BUCKETS,
    UNLABELED,
    LearningEventType,
    hint_bucket,
    knowledge_point_id,
    knowledge_point_name,
)

CREATED_AT = "2026-09-24T10:00:00+00:00"


def make_event(**overrides: object) -> LearningEventRecord:
    payload: dict[str, object] = {
        "event_id": "ev-1",
        "student_id": "stu-1",
        "event_type": LearningEventType.QUESTION,
        "dedup_key": "turn:1",
        "created_at": CREATED_AT,
    }
    payload.update(overrides)
    return build_learning_event(**payload)  # type: ignore[arg-type]


# ---------------------------------------------------------------- 正常构造


def test_event_type_accepts_member_and_value() -> None:
    assert make_event(event_type=LearningEventType.QUESTION).event_type == "question"
    assert make_event(event_type="answer_attempt").event_type == "answer_attempt"


def test_missing_knowledge_point_is_allowed() -> None:
    """缺科目/题型 → 知识点为 None（聚合时进「未标注」，不是错误）。"""
    event = make_event(subject=None, knowledge_point=None)

    assert event.knowledge_point is None
    assert event.subject is None


def test_blank_strings_become_none() -> None:
    event = make_event(subject="   ", knowledge_point="")

    assert event.subject is None
    assert event.knowledge_point is None


# ---------------------------------------------------------------- 明确拒绝


@pytest.mark.parametrize("bad_type", ["", "unknown_event", "QUESTION", "  "])
def test_unknown_event_type_is_rejected(bad_type: str) -> None:
    with pytest.raises(ValueError):
        make_event(event_type=bad_type)


@pytest.mark.parametrize("bad_hint", [-1, 7, "1", True, 2.5])
def test_invalid_hint_level_is_rejected(bad_hint: object) -> None:
    with pytest.raises(ValueError):
        make_event(hint_level=bad_hint)


@pytest.mark.parametrize("bad_success", [1, 0, "true"])
def test_invalid_success_is_rejected(bad_success: object) -> None:
    """`success` 只接受真布尔——1/0 不是布尔（避免把"计数"当"判定"用）。"""
    with pytest.raises(ValueError):
        make_event(success=bad_success)


@pytest.mark.parametrize("bad_duration", [-1, True, "100"])
def test_invalid_duration_is_rejected(bad_duration: object) -> None:
    with pytest.raises(ValueError):
        make_event(duration_ms=bad_duration)


@pytest.mark.parametrize("bad_key", ["", "   ", None])
def test_blank_dedup_key_is_rejected(bad_key: object) -> None:
    """幂等键不能空——空了唯一约束就形同虚设。"""
    with pytest.raises(ValueError):
        make_event(dedup_key=bad_key)


def test_blank_student_id_is_rejected() -> None:
    with pytest.raises(ValueError):
        make_event(student_id="  ")


def test_bad_created_at_is_rejected() -> None:
    with pytest.raises(ValueError):
        make_event(created_at="2026/09/24 10:00")


# ---------------------------------------------------------------- 口径函数


def test_knowledge_point_name_is_subject_times_question_type() -> None:
    assert knowledge_point_name("math", "problem_solving") == "数学·解题方法"
    assert knowledge_point_name("english", "translation") == "英语·词句翻译"
    assert knowledge_point_id("math", "problem_solving") == "math:problem_solving"


@pytest.mark.parametrize(
    ("subject", "question_type"),
    [(None, "fact"), ("math", None), ("未知科目", "fact"), ("math", "未知题型")],
)
def test_unknown_dimensions_do_not_invent_a_knowledge_point(
    subject: str | None, question_type: str | None
) -> None:
    """未知维度**不编造**知识点（明确处理：进「未标注」桶）。"""
    assert knowledge_point_name(subject, question_type) is None
    assert knowledge_point_id(subject, question_type) is None


@pytest.mark.parametrize(
    ("level", "bucket"),
    [(0, "L0-L2"), (2, "L0-L2"), (3, "L3-L4"), (4, "L3-L4"), (5, "L5-L6"), (6, "L5-L6")],
)
def test_hint_buckets_cover_every_level(level: int, bucket: str) -> None:
    assert hint_bucket(level) == bucket
    assert bucket in [name for name, _, _ in HINT_BUCKETS]


def test_missing_hint_level_falls_into_unlabeled_bucket() -> None:
    assert hint_bucket(None) == "unlabeled"
    assert taxonomy.HINT_BUCKET_LABELS["unlabeled"] == UNLABELED


def test_event_type_vocabulary_matches_schema_constants() -> None:
    """领域枚举与数据层字符串常量必须一致（否则落库的取值会飘）。"""
    from app.db.schema import LEARNING_EVENT_TYPES

    assert sorted(t.value for t in LearningEventType) == sorted(LEARNING_EVENT_TYPES)
