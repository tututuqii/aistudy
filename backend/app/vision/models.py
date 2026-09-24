"""错题识别结果的数据契约（V0.6.7）。

这是**唯一**允许构造识别结果的地方。上游是 4B 小模型，它的输出必须当成
不可信输入：字段可能缺、类型可能错、`confidence` 可能写成 `"高"`。
所有取值都在 `build_*` 里过一次，构造出来的对象才允许往下游走。

为什么 `questions` 允许为空
---------------------------
"图里没有可识别的题目"是一次**诚实的观察**，不是解析错误：学生可能拍到了空白页、
拍糊了、或者拍的根本不是作业。把它做成构造期异常，会让"没识别到"和"模型胡说八道"
变成同一种失败；而在契约层放行、由工作流层转成"识别失败，请重新上传"的明确状态，
两者才分得开。真正的结构错误（不是对象、字段类型不对）仍然照抛。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.vision.errors import InvalidExtractionError

__all__ = [
    "DEFAULT_LOW_CONFIDENCE_THRESHOLD",
    "ExtractedQuestion",
    "ExtractionResult",
    "build_extracted_question",
    "build_extraction_result",
]

#: 低于这个置信度就在 UI 上提示"识别可能不准，请核对"。
#: 取 0.6：实测印刷体题目稳定在 0.9 以上，手写与模糊图会明显掉下来。
DEFAULT_LOW_CONFIDENCE_THRESHOLD = 0.6

#: 单次识别最多接受多少道题。防的是"模型把一页例题全抄下来"这类跑偏输出，
#: 不是产品上限——V0.6.7 明确不做整页连续讲解。
MAX_QUESTIONS = 20

#: 每道题最多保留多少条步骤 / 批改痕迹。
MAX_LIST_ITEMS = 40


def _require_real(value: Any, *, field: str, origin: str) -> float:
    """校验一个 0～1 之间的实数。

    **必须单独挡布尔**：`isinstance(True, int)` 为真，不挡的话
    `confidence: true` 会被静默当成 1.0（满分置信度），
    这比"识别错了"更危险——它会让低置信度提示永远不出现。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidExtractionError(
            f"识别结果里的 {field} 不是数字",
            details={"field": field, "type": type(value).__name__, "origin": origin},
        )
    number = float(value)
    if not (0.0 <= number <= 1.0):
        raise InvalidExtractionError(
            f"识别结果里的 {field} 超出 0～1 范围",
            details={"field": field, "value": number, "origin": origin},
        )
    return number


def _require_text(
    value: Any,
    *,
    field: str,
    origin: str,
    allow_empty: bool = False,
) -> str:
    if not isinstance(value, str):
        raise InvalidExtractionError(
            f"识别结果里的 {field} 不是字符串",
            details={"field": field, "type": type(value).__name__, "origin": origin},
        )
    text = value.strip()
    if not text and not allow_empty:
        raise InvalidExtractionError(
            f"识别结果里的 {field} 是空的",
            details={"field": field, "origin": origin},
        )
    return text


def _text_list(
    value: Any,
    *,
    field: str,
    origin: str,
) -> tuple[str, ...]:
    """把"字符串数组"清洗成元组。

    非数组 / 元素非字符串 → 抛错（形状不对，不能猜）；
    元素是空白串 → **丢弃**（模型很爱在数组里塞空行，这不该让整次识别失败）；
    超过上限 → 截断（防跑偏输出把上下文撑爆）。
    """
    if value is None:
        return ()
    if isinstance(value, str):
        # 有的模型会把单元素数组写成裸字符串，这是可容忍的等价写法
        value = [value]
    if not isinstance(value, (list, tuple)):
        raise InvalidExtractionError(
            f"识别结果里的 {field} 不是数组",
            details={"field": field, "type": type(value).__name__, "origin": origin},
        )

    items: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise InvalidExtractionError(
                f"识别结果里的 {field} 含有非字符串元素",
                details={
                    "field": field,
                    "type": type(item).__name__,
                    "origin": origin,
                },
            )
        text = item.strip()
        if text:
            items.append(text)
        if len(items) >= MAX_LIST_ITEMS:
            break
    return tuple(items)


@dataclass(frozen=True)
class ExtractedQuestion:
    """从图片里识别出来的一道题。

    字段与 V0.6.7 spec 的结构一一对应。三个"允许为空"的字段是有意的：

    - `student_answer`：学生可能根本没写答案；
    - `suspected_error_step`：这道题可能是做对的（老师打了勾）；
    - `error_type`：同上。
    """

    question_text: str
    student_steps: tuple[str, ...]
    student_answer: str
    teacher_marks: tuple[str, ...]
    suspected_error_step: str
    error_type: str
    confidence: float

    @property
    def has_suspected_error(self) -> bool:
        """识别结果是否指向了某处错误。

        两个字段都空 = 没看出错（例如整题做对），这时引导的起点是"复述思路"
        而不是"订正某一步"。
        """
        return bool(self.suspected_error_step or self.error_type)

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_text": self.question_text,
            "student_steps": list(self.student_steps),
            "student_answer": self.student_answer,
            "teacher_marks": list(self.teacher_marks),
            "suspected_error_step": self.suspected_error_step,
            "error_type": self.error_type,
            "confidence": self.confidence,
        }


@dataclass(frozen=True)
class ExtractionResult:
    """一次图片识别的完整结果。

    `source` 记录结果是怎么来的（`vision_extraction` 表示模型识别，
    `manual_correction` 表示学生逐字改过），落库时用得上——
    将来排查"这道题为什么讲偏了"要看这个。
    """

    questions: tuple[ExtractedQuestion, ...]
    source: str
    low_confidence_threshold: float

    @property
    def is_empty(self) -> bool:
        """是否一道题都没识别到。"""
        return not self.questions

    @property
    def low_confidence_indexes(self) -> tuple[int, ...]:
        """置信度偏低的题目下标（0 起），供 UI 提示"请核对"。"""
        return tuple(
            index
            for index, question in enumerate(self.questions)
            if question.confidence < self.low_confidence_threshold
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "questions": [question.to_dict() for question in self.questions],
            "source": self.source,
            "low_confidence_threshold": self.low_confidence_threshold,
            "low_confidence_indexes": list(self.low_confidence_indexes),
        }


def build_extracted_question(
    *,
    question_text: Any,
    student_steps: Any = (),
    student_answer: Any = "",
    teacher_marks: Any = (),
    suspected_error_step: Any = "",
    error_type: Any = "",
    confidence: Any = 0.0,
    origin: str = "vision_extraction",
) -> ExtractedQuestion:
    """唯一构造入口：把一份**未经验证**的原始数据变成 `ExtractedQuestion`。

    参数全部按 `Any` 接收，就是为了让"上游给了错的类型"在这里被逮住，
    而不是在几层之后以 `AttributeError` 的形式炸出来。
    """
    return ExtractedQuestion(
        question_text=_require_text(
            question_text, field="question_text", origin=origin
        ),
        student_steps=_text_list(
            student_steps, field="student_steps", origin=origin
        ),
        student_answer=_require_text(
            student_answer,
            field="student_answer",
            origin=origin,
            allow_empty=True,
        ),
        teacher_marks=_text_list(teacher_marks, field="teacher_marks", origin=origin),
        suspected_error_step=_require_text(
            suspected_error_step,
            field="suspected_error_step",
            origin=origin,
            allow_empty=True,
        ),
        error_type=_require_text(
            error_type, field="error_type", origin=origin, allow_empty=True
        ),
        confidence=_require_real(confidence, field="confidence", origin=origin),
    )


def build_extraction_result(
    questions: Any,
    *,
    source: str = "vision_extraction",
    low_confidence_threshold: float = DEFAULT_LOW_CONFIDENCE_THRESHOLD,
) -> ExtractionResult:
    """唯一构造入口：把若干道已校验的题组装成一次识别结果。

    入参里的题目必须是 `ExtractedQuestion`——**不在这里顺手调用
    `build_extracted_question`**。因为那样会把"原始数据"与"已校验对象"两种
    输入混在同一个入口上，"某个字段到底校验过没有"就说不清了；
    解析原始数据是提取器的事，这里只负责组装。
    """
    if isinstance(questions, (str, bytes)) or not isinstance(questions, (list, tuple)):
        raise InvalidExtractionError(
            "识别结果的 questions 不是数组",
            details={"type": type(questions).__name__},
        )

    items: list[ExtractedQuestion] = []
    for item in questions:
        if not isinstance(item, ExtractedQuestion):
            raise InvalidExtractionError(
                "识别结果的 questions 里含有未校验的成员",
                details={"type": type(item).__name__},
            )
        items.append(item)
        if len(items) >= MAX_QUESTIONS:
            break

    if not isinstance(source, str) or not source.strip():
        raise InvalidExtractionError(
            "识别结果的 source 为空", details={"source": source}
        )

    return ExtractionResult(
        questions=tuple(items),
        source=source.strip(),
        low_confidence_threshold=_require_real(
            low_confidence_threshold,
            field="low_confidence_threshold",
            origin="build_extraction_result",
        ),
    )
