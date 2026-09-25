"""教学引擎的结构化异常（V0.6.1）。

与 `app.classifier.errors` 同样的两条注意：

1. `AppError.__init__` 取的是**关键字参数**，不会读子类的 `code` / `status_code`
   类属性。所以**每个直接继承 `AppError` 的基类**都必须覆写 `__init__` 把
   `self.code` / `self.status_code` 转发下去（V0.4 踩过：只写类属性会让错误码
   静默变成 `internal_error`）。这里的 `TeachingError` 就是那个基类，
   它的子类只写类属性即可。
2. `InvalidTeachingDecisionError` 是**内部契约违例**的信号，不是学生输入错误：
   教学决策由本项目的引擎/状态机产出，所以状态码是 500 而不是 422。
   它存在的意义是让"一个非法组合被放过"变成可断言的失败。
"""

from __future__ import annotations

from typing import Any

from fastapi import status

from app.core.errors import AppError


class TeachingError(AppError):
    """教学引擎异常基类。

    覆写 `__init__` 把子类的 `code` / `status_code` 转发给 `AppError`
    （`self.code` 是运行时多态的，所以子类只需声明类属性）。
    """

    code = "teaching_error"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message,
            code=self.code,
            status_code=self.status_code,
            details=details,
        )


class InvalidTeachingDecisionError(TeachingError):
    """教学决策违反数据契约。

    触发场景：枚举外取值、`hint_level` 与 `strategy` 不匹配、
    `allow_final_answer` 不是布尔、`reason_code` 空或含空白等。

    本版本没有对外路由，所以它不会变成给学生看的报错；它是给开发者与测试
    看的"契约被违反了"的明确信号。
    """

    code = "invalid_teaching_decision"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR


class UnknownQuestionTypeError(TeachingError):
    """策略选择器拿到一个不认识的问题类型。

    触发场景：`question_type` 不是字符串，或不在 `QUESTION_TYPE_STRATEGY`
    的键里（即不是 V0.5 的 12 个合法类别之一）。

    为什么不静默兜底：映射表已经覆盖全部合法类别，所以"查不到"意味着上游坏了。
    这时悄悄退回某个策略，会让"分类出错"表现成"教学策略出错"，更难排查。
    `None`（尚未分类）不在这里——它由选择器按 `GENERAL` 处理，不抛异常。

    状态码同样是 500：`question_type` 由本项目自己的分类器产出，
    走到这里属于内部契约被违反，不是学生输入错误。
    """

    code = "unknown_question_type"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR


class InvalidTeachingStateError(TeachingError):
    """教学状态违反数据契约（V0.6.3）。

    触发场景：状态枚举外取值、`ACTIVE` 却没有策略、`hint_level` 与 `strategy`
    不匹配、计数器为负或不是整数、`updated_at` 为空等。

    与 `InvalidTeachingDecisionError` 同样定位：教学状态由本项目自己的
    状态服务产出，走到这里说明内部契约被违反，所以是 500 而不是 422。
    """

    code = "invalid_teaching_state"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR


class EmptyTurnMessageError(TeachingError):
    """这一轮的消息为空。

    空消息不是"判不出"，而是调用方给错了输入——`strip()` 之后什么都没有的消息
    没有"这一轮说了什么"可言。与 `EmptyQuestionError` 同一个定位。

    V0.6.5 起由**追问识别**与 **Prompt 编译**共用：两边拿到的是同一条文本
    （学生这一轮的消息），"它是不是空的"只该有一个判断。
    """

    code = "empty_turn_message"
    status_code = 422


class EmptyStudentResponseError(TeachingError):
    """学生回答评估拿到了空回答（V0.6.4）。

    与 `EmptyTurnMessageError` 同一个定位：`strip()` 之后什么都没有的回答
    不存在"答得怎么样"这个问题，属于调用方给错输入，而不是"判不出"。
    """

    code = "empty_student_response"
    status_code = 422


class InvalidStudentResponseError(TeachingError):
    """学生回答评估的输入违反契约（V0.6.4）。

    触发场景：调用方直接传入了一个不认识的对象当评估结果（例如传了字符串
    `"CORRECT"` 而不是枚举成员）。与 `InvalidTeachingStateError` 一样是
    内部契约违例的信号，所以是 500 而不是 422。
    """

    code = "invalid_student_response"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR


class InvalidTeachingPromptError(TeachingError):
    """Prompt 编译的输入违反契约（V0.6.5）。

    触发场景：`decision` 不是 `TeachingDecision`、历史里混进了
    `ConversationTurn` 之外的东西、角色不是 user/assistant、
    `anchor_message_id` 不是正整数、科目/学段标签不是字符串等。

    与 `InvalidTeachingStateError` 同样定位：编译器的输入是本项目自己的编排层
    给的，走到这里说明内部契约被违反，所以是 500 而不是 422。
    **空消息不走这里**——它由 `EmptyTurnMessageError`（422）表达。
    """

    code = "invalid_teaching_prompt"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR


class InvalidTeachingStrictnessError(TeachingError):
    """教学严格程度的输入违反契约（V1.0）。

    触发场景：调用方给 `TeachingStateMachine.advance()` 传了字符串或别的对象
    当严格程度（应当传 `TeachingStrictness` 成员或 `None`）。

    为什么不"认不出来就当标准档"：那会把"配置项写错了"变成"教法悄悄变了"，
    而后者是这个项目最难排查的一类问题。内部契约违例一律响亮地失败。
    """

    code = "invalid_teaching_strictness"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR


__all__ = [
    "EmptyStudentResponseError",
    "EmptyTurnMessageError",
    "InvalidStudentResponseError",
    "InvalidTeachingDecisionError",
    "InvalidTeachingPromptError",
    "InvalidTeachingStateError",
    "InvalidTeachingStrictnessError",
    "TeachingError",
    "UnknownQuestionTypeError",
]
