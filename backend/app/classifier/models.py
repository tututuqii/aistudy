"""分类结果的数据契约。

`QuestionClassification` 就是 V0.5 要求的那份固定结构。四个必备字段：

```json
{
  "subject": "math",
  "question_type": "problem_solving",
  "difficulty": "elementary",
  "needs_guidance": true
}
```

在这四个之外，额外带上 `source` / `confidence` / `matched` / `fallback_reason`
四个**可追踪**字段：出了偏差要能一眼看出"这条是规则命中的、还是模型给的、
还是兜底降级的"。

所有构造都必须经过 `build_classification()`：它在唯一的地方校验枚举、
推导 `needs_guidance`，所以不可能出现"规则说需要引导、模型说不需要"这种分歧。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.classifier.errors import InvalidClassificationError
from app.classifier.taxonomy import (
    DIFFICULTIES,
    DIFFICULTY_LABELS,
    DIFFICULTY_UNKNOWN,
    QUESTION_TYPE_LABELS,
    QUESTION_TYPES,
    SUBJECT_LABELS,
    SUBJECTS,
    difficulty_label,
    needs_guidance_for,
    question_type_label,
    subject_label,
)

#: 结果来源：规则命中 / 模型判定 / 安全兜底
SOURCE_RULE = "rule"
SOURCE_MODEL = "model"
SOURCE_FALLBACK = "fallback"
SOURCES: tuple[str, ...] = (SOURCE_RULE, SOURCE_MODEL, SOURCE_FALLBACK)


@dataclass(frozen=True)
class QuestionClassification:
    """一个问题的分类结果（不可变）。"""

    subject: str
    question_type: str
    difficulty: str
    needs_guidance: bool
    #: 这条结果是怎么来的，见 `SOURCES`
    source: str = SOURCE_FALLBACK
    #: 规则命中时是规则的确定度；模型判定时固定偏低（本地 4B 模型的判定不宜过度自信）
    confidence: float = 0.0
    #: 命中的规则 id，或模型的标识
    matched: str = ""
    #: 只有 `source == SOURCE_FALLBACK` 时非空，说明为什么降级
    fallback_reason: str = ""
    #: 构造过程中做过的修正（例如模型给的 needs_guidance 与策略表不一致）
    notes: tuple[str, ...] = field(default=())

    def to_dict(self) -> dict[str, Any]:
        """转成对外结构：四个必备字段 + 中文名 + 可追踪字段。"""
        return {
            "subject": self.subject,
            "subject_label": subject_label(self.subject),
            "question_type": self.question_type,
            "question_type_label": question_type_label(self.question_type),
            "difficulty": self.difficulty,
            "difficulty_label": difficulty_label(self.difficulty),
            "needs_guidance": self.needs_guidance,
            "source": self.source,
            "confidence": self.confidence,
            "matched": self.matched,
            "fallback_reason": self.fallback_reason,
            "notes": list(self.notes),
        }


def _fail(field_name: str, value: object, allowed: tuple[str, ...], origin: str) -> None:
    raise InvalidClassificationError(
        f"分类结果里的 {field_name} 不在允许的取值范围内",
        details={
            "field": field_name,
            "value": value if isinstance(value, (str, int, float, bool)) else type(value).__name__,
            "allowed": list(allowed),
            "origin": origin,
        },
    )


def build_classification(
    *,
    subject: object,
    question_type: object,
    difficulty: object = DIFFICULTY_UNKNOWN,
    source: str = SOURCE_FALLBACK,
    confidence: float = 0.0,
    matched: str = "",
    fallback_reason: str = "",
    reported_needs_guidance: object | None = None,
    origin: str = "",
) -> QuestionClassification:
    """校验并构造分类结果。**唯一**的构造入口。

    - `subject` / `question_type` 必须是 `taxonomy` 里登记过的取值，
      否则抛 `InvalidClassificationError`（"拒绝模型自造类别"就落在这里）；
    - `difficulty` 缺省或为空串时按 `unknown` 处理；
    - `reported_needs_guidance` 非空时必须是布尔值，且**不会**被直接采信：
      `needs_guidance` 一律由 `question_type` 推导，不一致时记进 `notes`。
    """
    if subject not in SUBJECTS:
        _fail("subject", subject, SUBJECTS, origin)
    if question_type not in QUESTION_TYPES:
        _fail("question_type", question_type, QUESTION_TYPES, origin)

    resolved_difficulty = difficulty
    if resolved_difficulty is None or resolved_difficulty == "":
        resolved_difficulty = DIFFICULTY_UNKNOWN
    if resolved_difficulty not in DIFFICULTIES:
        _fail("difficulty", resolved_difficulty, DIFFICULTIES, origin)

    if source not in SOURCES:
        raise InvalidClassificationError(
            f"未知的分类结果来源：{source!r}",
            details={"field": "source", "value": source, "allowed": list(SOURCES)},
        )

    notes: list[str] = []
    derived = needs_guidance_for(question_type)  # type: ignore[arg-type]
    if reported_needs_guidance is not None:
        if not isinstance(reported_needs_guidance, bool):
            _fail("needs_guidance", reported_needs_guidance, ("true", "false"), origin)
        if reported_needs_guidance != derived:
            notes.append(
                f"needs_guidance 按 question_type={question_type} 推导为 {derived}，"
                f"上游给的 {reported_needs_guidance} 未被采信"
            )

    return QuestionClassification(
        subject=subject,  # type: ignore[arg-type]
        question_type=question_type,  # type: ignore[arg-type]
        difficulty=resolved_difficulty,  # type: ignore[arg-type]
        needs_guidance=derived,
        source=source,
        confidence=confidence,
        matched=matched,
        fallback_reason=fallback_reason,
        notes=tuple(notes),
    )


__all__ = [
    "DIFFICULTY_LABELS",
    "QUESTION_TYPE_LABELS",
    "SOURCES",
    "SOURCE_FALLBACK",
    "SOURCE_MODEL",
    "SOURCE_RULE",
    "SUBJECT_LABELS",
    "QuestionClassification",
    "build_classification",
]
