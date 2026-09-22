"""分类器的结构化异常。

全部继承 `AppError`，由 `app.core.errors` 统一转成错误响应结构。

注意两点：

1. `AppError.__init__` 取的是**关键字参数**，不会读子类的 `code` / `status_code`
   类属性，所以每个子类都必须一起覆写 `__init__` —— 只写类属性会让错误码
   静默变成 `internal_error`（V0.4 真的踩过一次）。
2. `InvalidClassificationError` 是**内部信号**：它表示上游给的类别不合法，
   正常路径下会被 `fallback.safe_fallback()` 接住并降级成 `general / other`，
   不会变成给学生的报错。保留成异常是为了让"为什么不采信模型"可被测试断言。
"""

from __future__ import annotations

from typing import Any

from fastapi import status

from app.core.errors import AppError


class ClassifierError(AppError):
    """分类器异常基类。"""

    code = "classifier_error"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message,
            code=self.code,
            status_code=self.status_code,
            details=details,
        )


class EmptyQuestionError(ClassifierError):
    """问题为空或只有空白。"""

    code = "empty_question"
    status_code = 422  # 与聊天接口的「message 不能为空」保持同一种语义


class InvalidClassificationError(ClassifierError):
    """上游给出的分类结果不合法（枚举外取值、缺字段、不是 JSON）。

    不直接回给前端：调用方必须接住它并走安全兜底。
    """

    code = "invalid_classification"
    status_code = status.HTTP_502_BAD_GATEWAY
