"""问题分类接口（V0.5）。

`POST /api/classify` 返回一个问题的分类结果。它**只读**：

- 不参与聊天生成（分类结果不会被喂回任何生成流程）；
- 不写数据库；
- 不改变任何既有接口的行为。

存在的意义是让分类结果可被观察：人工验收、端到端测试，以及后续版本接入策略前
先确认分类质量。请求体与 `POST /api/chat` 保持一致（同一个字段名与长度上限），
这样"把聊天请求原样丢给分类接口"就能对比两者的判断。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator

from app.classifier.base import QuestionClassifier
from app.classifier.service import get_question_classifier

router = APIRouter(tags=["classifier"])

#: 与 `app/api/chat.py` 的 `MAX_MESSAGE_CHARS` 保持一致（有一条测试守着等值），
#: 避免同一个问题在两个接口上一个能收发、另一个 422。
MAX_QUESTION_CHARS = 4000


class ClassifyRequest(BaseModel):
    """待分类的问题。字段名与 `ChatRequest` 一致。"""

    message: str = Field(
        min_length=1,
        max_length=MAX_QUESTION_CHARS,
        description="学生的问题，不能为空",
    )

    @field_validator("message")
    @classmethod
    def _strip_and_reject_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("message 不能为空")
        return stripped


class ClassificationResponse(BaseModel):
    """分类结果。

    前四个字段是 V0.5 规定的必备契约；其余是**可追踪**字段，用来说明这条结果
    是规则命中的、模型判定的，还是兜底降级的（以及为什么降级）。
    """

    subject: str = Field(description="科目枚举值")
    subject_label: str = Field(description="科目中文名")
    question_type: str = Field(description="问题类型枚举值")
    question_type_label: str = Field(description="问题类型中文名")
    difficulty: str = Field(description="难度枚举值")
    difficulty_label: str = Field(description="难度中文名")
    needs_guidance: bool = Field(
        description="是否属于需要引导（而非直接给答案）的类型，由 question_type 推导"
    )
    source: str = Field(description="结果来源：rule / model / fallback")
    confidence: float = Field(description="确定度，0~1")
    matched: str = Field(description="命中的规则标识或模型标识")
    fallback_reason: str = Field(description="降级原因，非兜底时为空")
    notes: list[str] = Field(description="构造过程中做过的修正说明")


@router.post(
    "/classify",
    response_model=ClassificationResponse,
    summary="问题分类（只读）",
    description=(
        "判断问题的科目、类型与难度。V0.5 中本接口只用于观察，"
        "分类结果不会影响聊天回答方式。"
    ),
)
async def classify(
    request: ClassifyRequest,
    classifier: QuestionClassifier = Depends(get_question_classifier),
) -> ClassificationResponse:
    result = await classifier.classify(request.message)
    return ClassificationResponse(**result.to_dict())
