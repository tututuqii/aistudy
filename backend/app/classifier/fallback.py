"""安全兜底：分类失败时给出一份合法结果，绝不把异常抛给聊天流程。

要点（对应 V0.5「分类失败时提供可追踪的安全 fallback，而不是让聊天接口崩溃」）：

- 兜底结果永远是 `general / other / unknown / needs_guidance=false` —— 它是
  "看不出科目"的诚实表述，而不是猜一个看似合理的答案。猜错会污染后续版本的
  教学策略，代价比"通用"大得多。
- **可追踪**：降级原因写进 `fallback_reason`，随响应一起返回，同时进日志
  （只记长度与原因，不记问题正文——学生的问题属于隐私）。
- 本函数不抛异常、不做 IO，可以在任何 `except` 分支里安全调用。
"""

from __future__ import annotations

from app.classifier.models import (
    SOURCE_FALLBACK,
    QuestionClassification,
    build_classification,
)
from app.classifier.taxonomy import (
    DIFFICULTY_UNKNOWN,
    QUESTION_TYPE_OTHER,
    SUBJECT_GENERAL,
)

__all__ = ["safe_fallback"]


def safe_fallback(
    question: str,
    *,
    reason: str,
    origin: str = "fallback",
) -> QuestionClassification:
    """构造兜底结果。

    `question` 只用于统计长度，不会被写进日志或响应。
    """
    return build_classification(
        subject=SUBJECT_GENERAL,
        question_type=QUESTION_TYPE_OTHER,
        difficulty=DIFFICULTY_UNKNOWN,
        source=SOURCE_FALLBACK,
        confidence=0.0,
        matched="",
        fallback_reason=reason,
        origin=origin,
    )
