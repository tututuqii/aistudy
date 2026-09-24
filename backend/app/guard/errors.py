"""Guard 的错误类型（V0.8）。

注意 `AppError` 子类的老规矩：直接继承 `AppError` 的**基类**必须覆写
`__init__` 转发 `code` / `status_code`，否则错误码会静默变成 `internal_error`
（V0.4 踩过，见 `app/db/errors.py` 同款说明）。
"""

from __future__ import annotations

from typing import Any

from fastapi import status

from app.core.errors import AppError

__all__ = [
    "GuardBlockedError",
    "GuardRewriteExhaustedError",
]


class GuardBlockedError(AppError):
    """内容被安全护栏拒绝（输入侧 BLOCK / 输出侧 BLOCK）。

    面向学生的文案保持中性、可行动，**不回显原文**——回显等于把
    "怎么触发护栏"教给学生。

    注意：`AppError.__init__` 只认关键字参数、不读子类类属性，所以子类
    **必须覆写 `__init__`** 转发 `code=self.code`（V0.4 踩过：只写类属性
    会让错误码静默变成 `internal_error`）。
    """

    code = "guard_blocked"
    status_code = status.HTTP_400_BAD_REQUEST

    def __init__(
        self,
        message: str,
        *,
        details: Any | None = None,
    ) -> None:
        super().__init__(
            message, code=self.code, status_code=self.status_code, details=details
        )


class GuardRewriteExhaustedError(AppError):
    """改写次数用完仍未通过护栏（V0.8：REWRITE 次数有限，防止生成循环）。

    503：这不是学生的问题，是这一轮生成始终不合规——换个问法或稍后再试。
    """

    code = "guard_rewrite_exhausted"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    def __init__(
        self,
        message: str,
        *,
        details: Any | None = None,
    ) -> None:
        super().__init__(
            message, code=self.code, status_code=self.status_code, details=details
        )
