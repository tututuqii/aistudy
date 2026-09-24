"""学习画像统计的逐项对账（V0.9）——**spec 验收项的可测形式**。

数据是 `tests/data/learning_events.json`（32 条事件 + 4 条错题），期望值是**人工
数出来**写进同一个文件的。本文件把聚合结果与期望逐项比对：

- 今日学习时间 / Session 数 / 问题数；
- 累计问题数、科目分布、提示分布、独立完成比例；
- 高频薄弱知识点、重复错误。

再加一组"边界"用例：空数据、缺失知识点、时间戳损坏、跨天边界。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.db.repository import LearningEventRecord, MistakeRecord
from app.profile.stats import build_summary, format_duration, local_day_bounds_utc
from app.profile.taxonomy import LearningEventType
from tests.learning_events import load_fixture


def to_event(payload: dict, student_id: str) -> LearningEventRecord:  # type: ignore[type-arg]
    """fixed fixture 里的 student_id 是文件级的，这里补进每条记录。"""
    return LearningEventRecord(**{"student_id": student_id, **payload})


def to_mistake(payload: dict, student_id: str) -> MistakeRecord:  # type: ignore[type-arg]
    return MistakeRecord(**{"student_id": student_id, **payload})


def summary_of(data: dict):  # type: ignore[no-untyped-def]
    student_id = data["student_id"]
    return build_summary(
        student_id=student_id,
        events=[to_event(item, student_id) for item in data["events"]],
        mistakes=[to_mistake(item, student_id) for item in data["mistakes"]],
        now=datetime.fromisoformat(data["now"]),
    )


@pytest.fixture()
def fixture_summary():  # type: ignore[no-untyped-def]
    return summary_of(load_fixture())


# ---------------------------------------------------------------- 今日


def test_today_metrics_match_hand_count(fixture_summary) -> None:  # type: ignore[no-untyped-def]
    expected = load_fixture()["expected"]["today"]

    assert fixture_summary["today"]["study_seconds"] == expected["study_seconds"]
    assert fixture_summary["today"]["study_display"] == expected["study_display"]
    assert fixture_summary["today"]["session_count"] == expected["session_count"]
    assert fixture_summary["today"]["question_count"] == expected["question_count"]
    assert fixture_summary["today"]["active_window"] == expected["active_window"]


# ---------------------------------------------------------------- 累计


def test_overall_counts_match_hand_count(fixture_summary) -> None:  # type: ignore[no-untyped-def]
    expected = load_fixture()["expected"]["overall"]
    overall = fixture_summary["overall"]

    assert overall["session_count"] == expected["session_count"]
    assert overall["question_count"] == expected["question_count"]
    assert overall["attempt_count"] == expected["attempt_count"]
    assert overall["event_count"] == expected["event_count"]


def test_subject_counts_match_hand_count(fixture_summary) -> None:  # type: ignore[no-untyped-def]
    expected = load_fixture()["expected"]["overall"]["subject_counts"]

    actual = {item["key"]: item["count"] for item in fixture_summary["overall"]["subject_counts"]}
    assert actual == expected
    # 数量降序 → 同数按键名升序（顺序稳定，页面不会每刷新一次跳一次）
    counts = [item["count"] for item in fixture_summary["overall"]["subject_counts"]]
    assert counts == sorted(counts, reverse=True)


def test_hint_distribution_matches_hand_count(fixture_summary) -> None:  # type: ignore[no-untyped-def]
    expected = load_fixture()["expected"]["overall"]["hint_distribution"]

    actual = {
        item["key"]: item["count"]
        for item in fixture_summary["overall"]["hint_distribution"]
    }
    assert actual == expected
    assert [item["key"] for item in fixture_summary["overall"]["hint_distribution"]] == [
        "L0-L2",
        "L3-L4",
        "L5-L6",
        "unlabeled",
    ]


def test_independent_completion_matches_hand_count(fixture_summary) -> None:  # type: ignore[no-untyped-def]
    expected = load_fixture()["expected"]["overall"]["independent_completion"]

    assert fixture_summary["overall"]["independent_completion"] == expected


# ---------------------------------------------------------------- 薄弱点 / 重复错误


def test_weak_knowledge_points_match_hand_count(fixture_summary) -> None:  # type: ignore[no-untyped-def]
    expected = load_fixture()["expected"]["weak_knowledge_points"]

    assert fixture_summary["weak_knowledge_points"] == expected


def test_repeated_errors_match_hand_count(fixture_summary) -> None:  # type: ignore[no-untyped-def]
    expected = load_fixture()["expected"]["repeated_errors"]

    assert fixture_summary["repeated_errors"] == expected


def test_definitions_are_shipped_with_the_numbers(fixture_summary) -> None:  # type: ignore[no-untyped-def]
    """口径跟着数字一起下发——数字有定义才可核对。"""
    definitions = fixture_summary["definitions"]

    assert "学习时间" in definitions["study_time"]
    assert "独立完成" in definitions["independent_completion"]
    assert "科目 × 题型" in definitions["knowledge_point_granularity"]


# ---------------------------------------------------------------- 边界


def test_empty_data_yields_zeros_not_errors() -> None:
    summary = build_summary(
        student_id="stu-empty",
        events=[],
        mistakes=[],
        now=datetime.fromisoformat("2026-09-24T21:00:00+08:00"),
    )

    assert summary["today"]["study_seconds"] == 0
    assert summary["today"]["active_window"] is None
    assert summary["overall"]["question_count"] == 0
    assert summary["overall"]["independent_completion"]["rate"] is None
    assert summary["weak_knowledge_points"] == []
    assert summary["repeated_errors"] == []


def test_missing_knowledge_point_goes_to_unlabeled_not_dropped() -> None:
    event = LearningEventRecord(
        id="ev-x",
        student_id="stu-x",
        session_id="ses-x",
        subject=None,
        knowledge_point=None,
        event_type=LearningEventType.ANSWER_ATTEMPT.value,
        hint_level=1,
        success=False,
        duration_ms=0,
        dedup_key="attempt:x",
        created_at="2026-09-24T02:00:00+00:00",
    )

    summary = build_summary(
        student_id="stu-x",
        events=[event],
        mistakes=[],
        now=datetime.fromisoformat("2026-09-24T21:00:00+08:00"),
    )

    assert summary["weak_knowledge_points"][0]["label"] == "未标注"
    assert summary["overall"]["subject_counts"] == []  # 没有提问事件，就没有科目分布


def test_broken_timestamp_does_not_break_the_today_window() -> None:
    broken = LearningEventRecord(
        id="ev-bad",
        student_id="stu-x",
        session_id="ses-x",
        subject="math",
        knowledge_point="数学·解题方法",
        event_type=LearningEventType.QUESTION.value,
        hint_level=1,
        success=None,
        duration_ms=60000,
        dedup_key="turn:bad",
        created_at="这不是时间",
    )

    summary = build_summary(
        student_id="stu-x",
        events=[broken],
        mistakes=[],
        now=datetime.fromisoformat("2026-09-24T21:00:00+08:00"),
    )

    assert summary["today"]["study_seconds"] == 0  # 进不了今日口径
    assert summary["overall"]["event_count"] == 1  # 但也没被丢掉
    assert summary["overall"]["question_count"] == 1


def test_day_boundary_is_local_not_utc() -> None:
    """本地 00:00 前后的两条事件必须分属两天（按 UTC 切会切错）。"""
    now = datetime.fromisoformat("2026-09-24T21:00:00+08:00")
    # 本地 09-23 23:30 → UTC 15:30（属于"昨天"）
    yesterday = LearningEventRecord(
        id="ev-y",
        student_id="stu-x",
        session_id="ses-x",
        subject="math",
        knowledge_point=None,
        event_type=LearningEventType.QUESTION.value,
        hint_level=None,
        success=None,
        duration_ms=60000,
        dedup_key="turn:y",
        created_at="2026-09-23T15:30:00+00:00",
    )
    # 本地 09-24 00:30 → UTC 16:30（属于"今天"）
    today = LearningEventRecord(
        id="ev-t",
        student_id="stu-x",
        session_id="ses-x",
        subject="math",
        knowledge_point=None,
        event_type=LearningEventType.QUESTION.value,
        hint_level=None,
        success=None,
        duration_ms=30000,
        dedup_key="turn:t",
        created_at="2026-09-23T16:30:00+00:00",
    )

    summary = build_summary(
        student_id="stu-x", events=[yesterday, today], mistakes=[], now=now
    )

    assert summary["today"]["question_count"] == 1
    assert summary["today"]["study_seconds"] == 30


def test_local_day_bounds_are_half_open() -> None:
    now = datetime.fromisoformat("2026-09-24T21:00:00+08:00")

    start, end = local_day_bounds_utc(now)

    assert start == datetime(2026, 9, 23, 16, 0, tzinfo=timezone.utc)
    assert end - start == timedelta(days=1)


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, "0 分钟"),
        (30, "不足 1 分钟"),
        (59, "不足 1 分钟"),
        (60, "1 分钟"),
        (745, "12 分钟"),
        (3600, "1 小时 0 分钟"),
        (4320, "1 小时 12 分钟"),
    ],
)
def test_duration_formatting(seconds: int, expected: str) -> None:
    assert format_duration(seconds) == expected
