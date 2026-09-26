"""模型辅助分类：规则拿不准时，用**严格结构化输出**让模型判定。

严格体现在三层，缺一不可：

1. **约束解码**：请求里带 `response_format={"type": "json_object"}`，
   llama-server 用语法约束保证输出是 JSON 对象（已实测可用）；
2. **解析**：只接受 JSON 对象本身，代码块围栏与前后噪声会被剥掉，
   但"整个回复里找不到 JSON 对象"一律算失败；
3. **枚举校验**：`subject` / `question_type` / `difficulty` 必须是
   `taxonomy` 登记过的取值，模型自造类别（例如 `sports`、`math_homework`）
   直接判失败——校验在 `models.build_classification()` 里，只有一处。

任何一步失败都**不会**往上抛：统一转成 `safe_fallback()`，并把原因写进
`fallback_reason`。唯一的例外是空问题（`EmptyQuestionError`）与被取消
（`asyncio.CancelledError` 必须原样上抛，否则取消流程会卡住）。

提示词里的枚举是从 `taxonomy` 拼出来的，不是手抄的——手抄一次，早晚会和
词表跑偏（有一条测试守着这件事）。
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.classifier.base import QuestionClassifier
from app.classifier.errors import EmptyQuestionError, InvalidClassificationError
from app.classifier.fallback import safe_fallback
from app.classifier.models import (
    SOURCE_MODEL,
    QuestionClassification,
    build_classification,
)
from app.classifier.taxonomy import (
    DIFFICULTIES,
    QUESTION_TYPES,
    SUBJECTS,
)
from app.core.logging import get_logger
from app.llm.base import LLMChatOptions, LLMClient
from app.llm.errors import LLMError

__all__ = [
    "CLASSIFIER_SYSTEM_PROMPT",
    "ModelAssistedClassifier",
    "extract_json_object",
]

logger = get_logger(__name__)

#: 分类只需要几十个 token；给太多反而容易让模型在 JSON 前后加解释
CLASSIFIER_MAX_TOKENS = 192

#: 分类是"照章办事"，不要发挥
CLASSIFIER_TEMPERATURE = 0.0

#: 模型判定的确定度固定偏低：本地 4B 模型在实测里会把
#: 「帮我修改这篇作文」的科目判成 english，不适合给出高置信
MODEL_CONFIDENCE = 0.5

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def _bullet(values: tuple[str, ...]) -> str:
    return ", ".join(values)


CLASSIFIER_SYSTEM_PROMPT = f"""你是「AI 学习助手」的问题分类器。判断学生问题的科目、类型和难度，**只输出一个 JSON 对象**，不要输出解释、不要使用 Markdown 代码块。

字段与允许的取值（只能从中选，不得自造）：
- subject: {_bullet(SUBJECTS)}
- question_type: {_bullet(QUESTION_TYPES)}
- difficulty: {_bullet(DIFFICULTIES)}
- needs_guidance: 布尔值

判断要点：
- 问某个**外文**词或句子的意思、要求翻译 → translation
- 问一个确定的值：数量、时间、地点、人物、公式、化学式、定理原文 → fact
- 问一个概念**是什么 / 什么意思 / 表示什么**，或问为什么、原理、区别、作用 → concept
- 给出具体题目问怎么做、怎么解、求值 → problem_solving
- 明确是作业题、课后题 → homework
- 要求出题、给练习题 → practice
- 要求写作文、续写、仿写 → writing
- 要求修改、批改、点评作文 → writing_review
- 分析错题、问为什么做错 → mistake_analysis
- 要求复习、总结、梳理考点 → review
- 打招呼、闲聊 → chat
- 看不出或不属于以上 → other

难度按问题里透露的年级判断（小学 elementary / 初中 junior / 高中 senior），
没有线索就用 unknown。

示例：
学生问题：长方形面积公式是什么
{{"subject": "math", "question_type": "fact", "difficulty": "unknown", "needs_guidance": false}}

学生问题：什么是质数
{{"subject": "math", "question_type": "concept", "difficulty": "unknown", "needs_guidance": false}}

学生问题：这道方程怎么做
{{"subject": "math", "question_type": "problem_solving", "difficulty": "unknown", "needs_guidance": true}}

学生问题：帮我修改这篇作文
{{"subject": "chinese", "question_type": "writing_review", "difficulty": "unknown", "needs_guidance": true}}
"""


def extract_json_object(text: str) -> Any:
    """从模型回复里取出 JSON 对象。

    容忍 Markdown 代码块围栏与前后噪声（本地模型偶尔会加"好的："之类的前缀），
    但取不到对象时返回 `None`，由调用方判失败——绝不"尽力解释"出一个结果。
    """
    stripped = text.strip()
    if not stripped:
        return None

    candidates: list[str] = []
    fenced = _CODE_FENCE_RE.search(stripped)
    if fenced:
        candidates.append(fenced.group(1).strip())

    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end > start:
        candidates.append(stripped[start : end + 1])

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


class ModelAssistedClassifier(QuestionClassifier):
    """用本地模型的严格结构化输出做分类。

    路由与上层只依赖 `QuestionClassifier` 接口，测试注入假客户端即可，
    不需要真实模型。
    """

    name = "model"

    def __init__(
        self,
        client: LLMClient,
        *,
        max_tokens: int = CLASSIFIER_MAX_TOKENS,
        temperature: float = CLASSIFIER_TEMPERATURE,
    ) -> None:
        self._client = client
        self._max_tokens = max_tokens
        self._temperature = temperature

    def _options(self) -> LLMChatOptions:
        return LLMChatOptions(
            system_prompt=CLASSIFIER_SYSTEM_PROMPT,
            request_json=True,
            temperature=self._temperature,
            max_tokens=self._max_tokens,
        )

    async def classify(self, question: str) -> QuestionClassification:
        text = question.strip()
        if not text:
            raise EmptyQuestionError("问题不能为空")

        try:
            reply = await self._client.chat(
                f"学生问题：{text}", options=self._options()
            )
        except LLMError as exc:
            # 模型服务没起来 / 超时 / 上游报错：降级，但不影响调用方
            logger.warning(
                "分类调用模型失败，改用安全兜底 | code=%s | question_chars=%d",
                exc.code,
                len(text),
            )
            return safe_fallback(
                text, reason=f"模型判定失败：{exc.code}", origin=self.name
            )

        payload = extract_json_object(reply.reply)
        if payload is None:
            logger.warning(
                "分类结果不是 JSON 对象，改用安全兜底 | question_chars=%d", len(text)
            )
            return safe_fallback(text, reason="模型没有输出 JSON 对象", origin=self.name)

        try:
            return build_classification(
                subject=payload.get("subject"),
                question_type=payload.get("question_type"),
                difficulty=payload.get("difficulty"),
                source=SOURCE_MODEL,
                confidence=MODEL_CONFIDENCE,
                matched="model",
                reported_needs_guidance=payload.get("needs_guidance"),
                origin=self.name,
            )
        except InvalidClassificationError as exc:
            # 模型自造类别 / 缺字段：不采信，降级
            logger.warning(
                "分类结果未通过校验，改用安全兜底 | question_chars=%d | %s | details=%s",
                len(text),
                exc.message,
                exc.details,
            )
            return safe_fallback(text, reason=exc.message, origin=self.name)
        except Exception:
            # 兜到这一层说明是程序缺陷，留完整堆栈便于定位，但不让它影响调用方
            logger.exception("分类结果处理出现未预期错误，改用安全兜底")
            return safe_fallback(text, reason="分类器内部错误", origin=self.name)
