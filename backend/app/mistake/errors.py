"""错题工作流的结构化异常（V0.6.7）。

状态码的取舍沿用项目既有规则：

- **学生给错了东西** → 422（图片不合法、没选题、下标越界）；
- **当前阶段不允许这个操作** → 409（还没传图就点确认、识别中又传一张）；
- **找不到 / 不是你的** → 404 / 403（与 Session 接口同一套规则）；
- **内部契约被违反** → 500（阶段迁移表被绕过）。
"""

from __future__ import annotations

from typing import Any

from fastapi import status

from app.core.errors import AppError


class MistakeError(AppError):
    """错题工作流的异常基类。

    覆写 `__init__` 把子类的 `code` / `status_code` 转发给 `AppError`
    （`self.code` 运行时多态，所以子类只写类属性即可）。
    """

    code = "mistake_error"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message,
            code=self.code,
            status_code=self.status_code,
            details=details,
        )


class MistakeWorkflowNotFoundError(MistakeError):
    """这次错题分析不存在（或已经随 Session 一起被清掉）。"""

    code = "mistake_workflow_not_found"
    status_code = status.HTTP_404_NOT_FOUND


class MistakeWorkflowForbiddenError(MistakeError):
    """这次错题分析属于别的设备。

    与 Session 的 `session_forbidden` 同一个定位：V0.7 之前没有账号体系，
    归属只能按本机匿名标识判断。
    """

    code = "mistake_workflow_forbidden"
    status_code = status.HTTP_403_FORBIDDEN


class MistakeStageError(MistakeError):
    """当前阶段不允许这个操作。

    触发场景：`AWAITING_IMAGE` 阶段直接点确认、`GUIDING` 阶段又传一张图、
    终态（`SOLVED` / `ABANDONED`）上做任何操作。

    这类错误**不是**学生的输入问题，而是"顺序不对"，所以是 409 而不是 422；
    前端应当据此把界面切回正确的那一步。
    """

    code = "mistake_stage_conflict"
    status_code = status.HTTP_409_CONFLICT


class InvalidQuestionSelectionError(MistakeError):
    """选题不合法。

    触发场景：图里有多道题却没选（`selected_index` 缺失）、下标越界、
    或者传了一个不是整数的下标。识别到多题时**必须由学生选一道**，
    系统不替他决定，也不连续讲解。
    """

    code = "invalid_question_selection"
    status_code = 422


class InvalidMistakeTransitionError(MistakeError):
    """阶段迁移违反迁移表。

    与 `InvalidTeachingStateError` 同一个定位：阶段由本项目自己的服务层推进，
    走到这里说明迁移表被绕过了，属于内部契约违例，所以是 500 而不是 409。
    `MistakeStageError`（409）才是学生可见的"顺序不对"。
    """

    code = "invalid_mistake_transition"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR


__all__ = [
    "InvalidMistakeTransitionError",
    "InvalidQuestionSelectionError",
    "MistakeError",
    "MistakeStageError",
    "MistakeWorkflowForbiddenError",
    "MistakeWorkflowNotFoundError",
]
