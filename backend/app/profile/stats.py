"""学习画像的确定性聚合（V0.9）。

**所有数字都在这里由事实算出**：输入是事件流水（`LearningEventRecord`，
以及错题记录 `MistakeRecord`），输出是 Dashboard 直接展示的结构。
没有 SQL 聚合方言、没有 LLM 参与——纯函数，所以"数据库里手工数出来的数
和页面上显示的必须完全一致"这件事可以被测试逐项钉死。

口径（同时通过 API 的 `definitions` 字段外发，见 `taxonomy.py`）：

- **今日学习时间** = 今天各次作答的实际耗时之和（`duration_ms`）；
- **提示分布** = 事件按 `hint_level` 分桶（L0-L2 / L3-L4 / L5-L6），
  没有等级的事件进"未标注"桶——不静默丢弃；
- **独立完成比例** = 低提示（L0-L2）下答对数 ÷ 有对错判定的作答数；
- **薄弱知识点** = 出过错的知识点按（作答失败数 + 错题数）排序；
- **重复错误** = 同一（知识点, 错误类型）出现 2 次及以上。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from app.db.repository import LearningEventRecord, MistakeRecord
from app.profile.taxonomy import (
    HINT_BUCKETS,
    HINT_BUCKET_LABELS,
    INDEPENDENT_COMPLETION_DEFINITION,
    INDEPENDENT_MAX_HINT_LEVEL,
    STUDY_TIME_DEFINITION,
    SUBJECT_LABELS,
    UNLABELED,
    LearningEventType,
    hint_bucket,
)

__all__ = [
    "build_summary",
    "local_day_bounds_utc",
    "format_duration",
]

#: 薄弱知识点最多展示几个
MAX_WEAK_POINTS = 5
#: 重复错误最多展示几组
MAX_REPEATED_ERRORS = 5


def local_day_bounds_utc(now: datetime) -> tuple[datetime, datetime]:
    """把"今天的本地自然日"换算成 UTC 边界（左闭右开）。

    事件时间戳统一是 UTC（`repository._now()`），而"今天"是**使用者眼里的今天**，
    所以边界必须按本地时区算完再换算——直接拿 UTC 日期切会把晚上 8 点后
    学的东西算到第二天。
    """
    local_now = now.astimezone()
    start_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def _parse_iso(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def format_duration(seconds: int) -> str:
    """耗时的人类可读形式（不足 1 分钟说清楚是"不足 1 分钟"）。"""
    if seconds <= 0:
        return "0 分钟"
    if seconds < 60:
        return "不足 1 分钟"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} 分钟"
    hours, rest = divmod(minutes, 60)
    return f"{hours} 小时 {rest} 分钟"


@dataclass(frozen=True)
class CountItem:
    """一个计数条目（科目数、提示桶数……）。"""

    key: str
    label: str
    count: int

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "label": self.label, "count": self.count}


def _sorted_counts(counter: dict[str, int], labels: dict[str, str]) -> list[CountItem]:
    """计数 → 列表：先按次数降序，再按键名升序（顺序稳定，便于对账）。"""
    return [
        CountItem(key=key, label=labels.get(key, key), count=count)
        for key, count in sorted(counter.items(), key=lambda item: (-item[1], item[0]))
    ]


def build_summary(
    *,
    student_id: str,
    events: list[LearningEventRecord],
    mistakes: list[MistakeRecord],
    now: datetime,
) -> dict[str, Any]:
    """把事件与错题算成 Dashboard 的结构（纯函数，可穷举测试）。"""
    start_utc, end_utc = local_day_bounds_utc(now)

    local_now = now.astimezone()
    # ---- 今日 -----------------------------------------------------------
    today_events: list[LearningEventRecord] = []
    for event in events:
        moment = _parse_iso(event.created_at)
        if moment is None:
            continue  # 时间戳坏的记录不进今日口径（也不会污染总量：它仍在 overall 里）
        if start_utc <= moment < end_utc:
            today_events.append(event)

    today_seconds = sum(event.duration_ms for event in today_events) // 1000
    today_sessions = {e.session_id for e in today_events if e.session_id}
    today_questions = [
        e for e in today_events if e.event_type == LearningEventType.QUESTION.value
    ]
    today_moments = sorted(
        moment
        for moment in (_parse_iso(e.created_at) for e in today_events)
        if moment is not None
    )
    active_window = None
    if today_moments:
        first = today_moments[0].astimezone(local_now.tzinfo)
        last = today_moments[-1].astimezone(local_now.tzinfo)
        active_window = {
            "first": first.strftime("%H:%M"),
            "last": last.strftime("%H:%M"),
        }

    # ---- 累计 -----------------------------------------------------------
    subject_counter: dict[str, int] = {}
    hint_counter: dict[str, int] = {name: 0 for name, _, _ in HINT_BUCKETS}
    hint_counter["unlabeled"] = 0
    attempt_total = 0
    independent_total = 0
    question_total = 0
    session_ids = {e.session_id for e in events if e.session_id}
    attempt_type = LearningEventType.ANSWER_ATTEMPT.value

    for event in events:
        if event.event_type == LearningEventType.QUESTION.value:
            question_total += 1
            subject_counter[event.subject or "unlabeled"] = (
                subject_counter.get(event.subject or "unlabeled", 0) + 1
            )
        hint_counter[hint_bucket(event.hint_level)] += 1
        # "作答"只认 answer_attempt：错题确认/订正/放弃事件也带 success，
        # 但它们不是学生的一次作答，混进来会把独立完成比例的分母灌水。
        if event.event_type == attempt_type and event.success is not None:
            attempt_total += 1
            if (
                event.success
                and event.hint_level is not None
                and event.hint_level <= INDEPENDENT_MAX_HINT_LEVEL
            ):
                independent_total += 1

    subject_labels = dict(_DISPLAY_SUBJECT_LABELS)
    independent = {
        "completed": independent_total,
        "total": attempt_total,
        "rate": (round(independent_total / attempt_total, 4) if attempt_total else None),
    }

    # ---- 薄弱知识点 -----------------------------------------------------
    per_point: dict[str, dict[str, int]] = {}
    for event in events:
        if event.event_type != attempt_type or event.success is None:
            continue
        point = event.knowledge_point or UNLABELED
        bucket = per_point.setdefault(point, {"attempts": 0, "failures": 0, "mistakes": 0})
        bucket["attempts"] += 1
        if not event.success:
            bucket["failures"] += 1
    for mistake in mistakes:
        point = mistake.knowledge_point or UNLABELED
        bucket = per_point.setdefault(point, {"attempts": 0, "failures": 0, "mistakes": 0})
        bucket["mistakes"] += 1
        if mistake.final_correct is False:
            bucket["failures"] += 1

    weak = [
        {
            "label": point,
            "attempts": data["attempts"],
            "failures": data["failures"],
            "mistakes": data["mistakes"],
            "weight": data["failures"] + data["mistakes"],
        }
        for point, data in per_point.items()
        if data["failures"] + data["mistakes"] > 0
    ]
    weak.sort(key=lambda item: (-item["weight"], item["label"]))
    weak = weak[:MAX_WEAK_POINTS]

    # ---- 重复错误 -------------------------------------------------------
    repeated_counter: dict[tuple[str, str], int] = {}
    for mistake in mistakes:
        key = (mistake.knowledge_point or UNLABELED, mistake.error_type or UNLABELED)
        repeated_counter[key] = repeated_counter.get(key, 0) + 1
    repeated = [
        {"knowledge_point": point, "error_type": error_type, "count": count}
        for (point, error_type), count in repeated_counter.items()
        if count >= 2
    ]
    repeated.sort(key=lambda item: (-item["count"], item["knowledge_point"]))

    return {
        "student_id": student_id,
        "generated_at": now.astimezone(timezone.utc).isoformat(timespec="milliseconds"),
        "today": {
            "study_seconds": today_seconds,
            "study_display": format_duration(today_seconds),
            "session_count": len(today_sessions),
            "question_count": len(today_questions),
            "active_window": active_window,
        },
        "overall": {
            "session_count": len(session_ids),
            "question_count": question_total,
            "attempt_count": attempt_total,
            "event_count": len(events),
            "subject_counts": [i.to_dict() for i in _sorted_counts(subject_counter, subject_labels)],
            "hint_distribution": [
                {
                    "key": name,
                    "label": HINT_BUCKET_LABELS[name],
                    "count": hint_counter[name],
                }
                for name, _, _ in HINT_BUCKETS
            ]
            + [
                {
                    "key": "unlabeled",
                    "label": HINT_BUCKET_LABELS["unlabeled"],
                    "count": hint_counter["unlabeled"],
                }
            ],
            "independent_completion": independent,
        },
        "weak_knowledge_points": weak,
        "repeated_errors": repeated[:MAX_REPEATED_ERRORS],
        "definitions": {
            "study_time": STUDY_TIME_DEFINITION,
            "independent_completion": INDEPENDENT_COMPLETION_DEFINITION,
            "knowledge_point_granularity": (
                "知识点粒度 = 科目 × 题型（由确定性映射得到），"
                "缺少科目或题型的学习行为归入「未标注」。"
            ),
        },
    }


def _subject_labels() -> dict[str, str]:
    labels = dict(SUBJECT_LABELS)
    labels["unlabeled"] = UNLABELED
    return labels


#: 科目显示名 + "未标注"桶（模块级常量，避免每次聚合重建）
_DISPLAY_SUBJECT_LABELS: dict[str, str] = _subject_labels()
