"""学习事件的契约与唯一构造入口（V0.9）。

和分类结果、教学决策一样：**任何学习事件都只能经 `build_learning_event()`
构造**。它校验事件类型、等级范围、可数性与幂等键，然后产出数据层的
`LearningEventRecord`（记录类定义在 `app/db/repository.py`，与其它记录同处——
依赖方向恒为 `profile -> db`，数据层不认识领域枚举）。

校验规则
--------

- `event_type` 必须在词表里（未知类型**直接拒绝**，不静默降级——记录器会
  记一条日志并跳过，绝不把脏数据写进画像）；
- `hint_level` 只能是 `None` 或 0~6 的整数（**挡布尔**：`True` 不是等级）；
- `success` 只能是 `None` / `True` / `False`（同样挡 int）；
- `duration_ms` 是非负整数（挡布尔）；
- `dedup_key` 必须非空且无空白——幂等全靠它，空键会让唯一约束形同虚设；
- `student_id` 不能为空。

读数侧不做二次构造：`Repository` 返回的就是 `LearningEventRecord`，
聚合层（`stats.py`）直接在它上面算——**统计只读事实，不改写事实**。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.db.repository import LearningEventRecord
from app.profile.taxonomy import EVENT_TYPE_LABELS, LearningEventType

__all__ = ["build_learning_event"]

MIN_HINT_LEVEL = 0
MAX_HINT_LEVEL = 6


def _require_text(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} 必须是字符串")
    if not value.strip():
        raise ValueError(f"{field_name} 不能为空")
    return value.strip()


def _optional_text(value: Any, *, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} 必须是字符串或 None")
    return value.strip() or None


def _validate_hint_level(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("hint_level 必须是 0~6 的整数或 None")
    if not MIN_HINT_LEVEL <= value <= MAX_HINT_LEVEL:
        raise ValueError(f"hint_level 必须在 {MIN_HINT_LEVEL}~{MAX_HINT_LEVEL} 之间")
    return value


def _validate_success(value: Any) -> bool | None:
    if value is None or isinstance(value, bool):
        return value
    raise ValueError("success 必须是 True / False / None")


def _validate_duration(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("duration_ms 必须是非负整数")
    if value < 0:
        raise ValueError("duration_ms 不能为负")
    return value


def build_learning_event(
    *,
    event_id: str,
    student_id: str,
    event_type: str | LearningEventType,
    dedup_key: str,
    created_at: str,
    session_id: str | None = None,
    subject: str | None = None,
    knowledge_point: str | None = None,
    hint_level: int | None = None,
    success: bool | None = None,
    duration_ms: int = 0,
) -> LearningEventRecord:
    """唯一的学习事件构造入口（校验后产出数据层记录）。"""
    if isinstance(event_type, LearningEventType):
        type_value = event_type.value
    elif isinstance(event_type, str) and event_type in EVENT_TYPE_LABELS:
        type_value = event_type
    else:
        raise ValueError(f"未知的学习事件类型：{event_type!r}")

    try:
        datetime.fromisoformat(created_at)
    except (TypeError, ValueError) as exc:
        raise ValueError("created_at 必须是 ISO 8601 时间字符串") from exc

    return LearningEventRecord(
        id=_require_text(event_id, field_name="event_id"),
        student_id=_require_text(student_id, field_name="student_id"),
        session_id=_optional_text(session_id, field_name="session_id"),
        subject=_optional_text(subject, field_name="subject"),
        knowledge_point=_optional_text(knowledge_point, field_name="knowledge_point"),
        event_type=type_value,
        hint_level=_validate_hint_level(hint_level),
        success=_validate_success(success),
        duration_ms=_validate_duration(duration_ms),
        dedup_key=_require_text(dedup_key, field_name="dedup_key"),
        created_at=created_at,
    )
