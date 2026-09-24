"""数据库与 Session 的结构化异常。

全部继承 `app.core.errors.AppError`，由全局异常处理器转成统一错误结构：

```json
{"error": {"code": "session_finished", "message": "…", "details": null, "request_id": "…"}}
```

约束：
- `details` 只放 id、状态、路径这类诊断信息；
- 不得放学生正文、完整 Prompt 或思考内容。

⚠️ 写新的异常类时必须一起覆写 `__init__`
-----------------------------------------
`AppError.__init__` 接受的是**关键字参数** `code` / `status_code`，默认值是
`internal_error` / 500，它**不会**去读子类上定义的 `code` / `status_code` 类属性。
所以只写类属性、不覆写 `__init__` 的子类，抛出后的错误码会静默变成
`internal_error`（本仓库真的踩过：`StorageError` 一度返回 `internal_error`）。
照抄下面 `SessionError` / `StorageError` 的写法即可。
"""

from __future__ import annotations

from typing import Any

from fastapi import status

from app.core.errors import AppError


class SessionError(AppError):
    """Session 领域异常基类。"""

    code = "session_error"
    status_code = status.HTTP_400_BAD_REQUEST

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message,
            code=self.code,
            status_code=self.status_code,
            details=details,
        )


class SessionNotFoundError(SessionError):
    """Session 不存在（从未创建，或数据库被重置）。"""

    code = "session_not_found"
    status_code = status.HTTP_404_NOT_FOUND


class SessionFinishedError(SessionError):
    """Session 已经结束，不能再读也不能再写。

    V0.4 对「已结束」的判断是统一的：不区分读写，一律拒绝。
    """

    code = "session_finished"
    status_code = status.HTTP_409_CONFLICT


class SessionForbiddenError(SessionError):
    """Session 存在，但属于另一个学生。

    与 `session_not_found` 分开，是为了让前端能提示「这不是本机的学习记录」，
    而不是笼统地说「找不到」。
    """

    code = "session_forbidden"
    status_code = status.HTTP_403_FORBIDDEN


class InvalidStudentIdError(SessionError):
    """学生标识不合法（超长或含非法字符）。"""

    code = "invalid_student_id"
    status_code = status.HTTP_400_BAD_REQUEST


class EmptyMessageError(AppError):
    """拒绝把「没有内容」的提问或回答写进数据库。

    空白（`strip()` 之后为空）的消息不是有效内容：存下来只会让学习记录
    多出一堆看不见的空条，恢复时还会显示成空气泡。所以数据访问层直接拒绝，
    而不是指望每个调用方都记得先判空。

    正常情况下调用方（聊天路由）会先一步把空白回答转成
    `llm_empty_response`，所以这个异常是**最后一道守卫**，用来兜住将来新增的
    写入路径。
    """

    code = "empty_message"
    # 用字面量：starlette 1.6 起把常量改名为 HTTP_422_UNPROCESSABLE_CONTENT，
    # 写死数字可以避免版本差异带来的弃用告警。
    status_code = 422

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message,
            code=self.code,
            status_code=self.status_code,
            details=details,
        )


class TeachingStateConflictError(AppError):
    """教学状态写入碰到数据库约束（V0.6.3）。

    触发场景：同一个 Session 出现第二行 ACTIVE，或 `anchor_message_id` 指向
    不存在的消息。用 409 而不是 500——这是"当前状态不允许这次写入"，
    重试或刷新即可，不是服务故障。

    正常路径几乎不会遇到它：写教学状态走的是 `BEGIN IMMEDIATE` 事务，
    并发推进会被写锁排成队。它存在是为了让"绕过仓库直接写"这类错误
    立刻失败，而不是安静地留下两个活动状态。
    """

    code = "teaching_state_conflict"
    status_code = status.HTTP_409_CONFLICT

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message,
            code=self.code,
            status_code=self.status_code,
            details=details,
        )


class StorageError(AppError):
    """数据库层面的故障：打不开文件、语句执行失败、版本高于程序支持。"""

    code = "storage_error"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message,
            code=self.code,
            status_code=self.status_code,
            details=details,
        )
