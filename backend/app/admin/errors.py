"""家长权限与配置项的异常（V1.0）。

`AppError` 的老规矩在这里同样适用（V0.4 起反复踩过）：`AppError.__init__`
只认关键字参数、不读子类的 `code` / `status_code` 类属性，所以**每个直接继承
`AppError` 的基类**都必须覆写 `__init__` 把两者转发下去。这里所有错误都直接
继承 `AppError`，因此每一个都自己覆写。

还有一条 V1.0 的纪律：**这些错误的 message 与 details 里永远不出现密码**。
所以 `AdminAuthError` 的 details 只有"为什么不行"的类别，没有输入内容。
"""

from __future__ import annotations

from typing import Any

from fastapi import status

from app.core.errors import AppError

__all__ = [
    "AdminAuthError",
    "AdminLockedError",
    "AdminPasswordRequiredError",
    "AdminPasswordWeakError",
    "InvalidSettingError",
]


class AdminAuthError(AppError):
    """没登录、令牌无效或已过期（401）。

    三种情况合并成一个错误码是刻意的：区分"令牌不存在"和"令牌错了"对
    攻击者有用，对家长没用。
    """

    code = "admin_unauthorized"
    status_code = status.HTTP_401_UNAUTHORIZED

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message, code=self.code, status_code=self.status_code, details=details
        )


class AdminLockedError(AppError):
    """登录失败次数超过窗口上限（429：稍后再试，不是学生的错）。

    `details.retry_after_seconds` 给前端倒计时用。
    """

    code = "admin_too_many_attempts"
    status_code = status.HTTP_429_TOO_MANY_REQUESTS

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message, code=self.code, status_code=self.status_code, details=details
        )


class AdminPasswordRequiredError(AppError):
    """还没有设置家长密码（409：这是一个需要人来完成的初始化步骤）。

    没有默认密码是这个版本最重要的一条安全底线——内置一个"大家都知道的密码"
    等于没有密码。第一次打开后台时必须自己设一个。
    """

    code = "admin_password_not_configured"
    status_code = status.HTTP_409_CONFLICT

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message, code=self.code, status_code=self.status_code, details=details
        )


class AdminPasswordWeakError(AppError):
    """新设的家长密码不符合最低要求（422）。

    家庭场景不强制大小写+符号+数字那一套（只会把家长推到便签纸上），
    只要求长度与"不是纯重复字符"。
    """

    code = "admin_password_too_weak"
    status_code = 422

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message, code=self.code, status_code=self.status_code, details=details
        )


class InvalidSettingError(AppError):
    """配置项的键不认识或取值不在允许集合里（422，学生/家长输入错误）。"""

    code = "invalid_setting"
    status_code = 422

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message, code=self.code, status_code=self.status_code, details=details
        )
