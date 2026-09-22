"""模型辅助分类：严格结构化输出、枚举校验与安全兜底。

全部用假客户端，不依赖真实模型、真实网络或 API Key。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import pytest

from app.classifier.errors import EmptyQuestionError
from app.classifier.model import (
    CLASSIFIER_MAX_TOKENS,
    CLASSIFIER_SYSTEM_PROMPT,
    CLASSIFIER_TEMPERATURE,
    MODEL_CONFIDENCE,
    ModelAssistedClassifier,
    extract_json_object,
)
from app.classifier.models import SOURCE_FALLBACK, SOURCE_MODEL, QuestionClassification
from app.classifier.taxonomy import QUESTION_TYPES, SUBJECTS
from app.llm.base import LLMChatOptions, LLMClient, LLMReply, LLMStreamDelta
from app.llm.errors import LLMEmptyResponseError, LLMUnavailableError

MODEL = "Qwen3.5-4B-Q4_K_M"


class ScriptedLLMClient(LLMClient):
    """按脚本返回的假客户端；记录每次调用收到的消息与选项。"""

    provider = "local"
    model_name = MODEL

    def __init__(self, *, reply: str = "", error: Exception | None = None) -> None:
        self._reply = reply
        self._error = error
        self.calls: list[tuple[str, LLMChatOptions | None]] = []

    async def chat(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> LLMReply:
        self.calls.append((message, options))
        if self._error is not None:
            raise self._error
        return LLMReply(reply=self._reply, provider=self.provider, model=MODEL)

    def astream(self, message: str) -> AsyncIterator[LLMStreamDelta]:
        async def _generate() -> AsyncIterator[LLMStreamDelta]:
            if False:  # pragma: no cover - 只是让函数体是异步生成器
                yield LLMStreamDelta()

        return _generate()

    async def aclose(self) -> None:
        return None


def classify_with(reply: str, question: str = "圆的面积") -> QuestionClassification:
    client = ScriptedLLMClient(reply=reply)
    return asyncio.run(ModelAssistedClassifier(client).classify(question))


def payload(**overrides: object) -> str:
    base = {
        "subject": "math",
        "question_type": "problem_solving",
        "difficulty": "unknown",
        "needs_guidance": True,
    }
    base.update(overrides)
    return json.dumps(base, ensure_ascii=False)


# ------------------------------------------------------------ JSON 提取


def test_extract_plain_json_object() -> None:
    assert extract_json_object('{"a": 1}') == {"a": 1}


def test_extract_json_from_code_fence() -> None:
    raw = '```json\n{"subject": "math"}\n```'

    assert extract_json_object(raw) == {"subject": "math"}


def test_extract_json_with_chatter_around_it() -> None:
    """本地模型偶尔会加一句"好的："，从噪声里取对象是可以的。"""
    raw = '好的，分类结果如下：{"subject": "math"} 希望有帮助'

    assert extract_json_object(raw) == {"subject": "math"}


def test_extract_json_handles_nested_objects() -> None:
    raw = '前缀 {"subject": "math", "extra": {"a": 1}} 后缀'

    assert extract_json_object(raw) == {"subject": "math", "extra": {"a": 1}}


@pytest.mark.parametrize("raw", ["", "   ", "完全不是 JSON", "[1, 2, 3]", '"just a string"'])
def test_extract_json_rejects_non_objects(raw: str) -> None:
    """取不到对象就返回 None，绝不"尽力解释"出一个结果。"""
    assert extract_json_object(raw) is None


# ------------------------------------------------------------ 正常路径


def test_model_result_is_marked_as_model_sourced() -> None:
    result = classify_with(payload())

    assert result.source == SOURCE_MODEL
    assert result.matched == "model"
    assert result.confidence == MODEL_CONFIDENCE
    assert result.subject == "math"
    assert result.question_type == "problem_solving"


def test_needs_guidance_is_derived_not_taken_from_the_model() -> None:
    """模型说 problem_solving 不需要引导，也不采信——策略只在词表里定义。"""
    result = classify_with(payload(question_type="problem_solving", needs_guidance=False))

    assert result.needs_guidance is True
    assert result.notes, "纠正过就要留下痕迹，方便排查"


def test_matching_needs_guidance_leaves_no_note() -> None:
    result = classify_with(payload(question_type="fact", needs_guidance=False))

    assert result.needs_guidance is False
    assert result.notes == ()


def test_missing_difficulty_defaults_to_unknown() -> None:
    raw = json.dumps({"subject": "math", "question_type": "fact"}, ensure_ascii=False)

    assert classify_with(raw).difficulty == "unknown"


@pytest.mark.parametrize("subject", ["physics", "chemistry", "biology", "history"])
def test_all_documented_subjects_are_accepted(subject: str) -> None:
    assert classify_with(payload(subject=subject)).subject == subject


# ------------------------------------------------------------ 拒绝自造类别


def test_invented_subject_falls_back() -> None:
    """模型自造科目（sports）必须被拒，而不是原样返回。"""
    result = classify_with(payload(subject="sports"))

    assert result.source == SOURCE_FALLBACK
    assert result.subject == "general"
    assert result.question_type == "other"
    assert "subject" in result.fallback_reason


def test_invented_question_type_falls_back() -> None:
    result = classify_with(payload(question_type="math_homework"))

    assert result.source == SOURCE_FALLBACK
    assert "question_type" in result.fallback_reason


def test_invented_difficulty_falls_back() -> None:
    result = classify_with(payload(difficulty="college"))

    assert result.source == SOURCE_FALLBACK
    assert "difficulty" in result.fallback_reason


def test_missing_subject_falls_back() -> None:
    raw = json.dumps({"question_type": "fact"}, ensure_ascii=False)

    assert classify_with(raw).source == SOURCE_FALLBACK


def test_non_boolean_needs_guidance_is_rejected() -> None:
    result = classify_with(payload(needs_guidance="yes"))

    assert result.source == SOURCE_FALLBACK
    assert "needs_guidance" in result.fallback_reason


def test_non_json_reply_falls_back() -> None:
    result = classify_with("这个问题的科目是数学。")

    assert result.source == SOURCE_FALLBACK
    assert result.fallback_reason == "模型没有输出 JSON 对象"


def test_fallback_keeps_the_original_reason_traceable() -> None:
    result = classify_with(payload(subject="sports"))

    assert result.fallback_reason
    assert result.source == SOURCE_FALLBACK
    assert result.matched == ""


# ------------------------------------------------------------ 上游故障


def test_unavailable_model_falls_back_instead_of_raising() -> None:
    """模型服务没起来不能把调用方带崩——这是 V0.5 的硬要求。"""
    client = ScriptedLLMClient(error=LLMUnavailableError("连不上模型服务"))
    result = asyncio.run(ModelAssistedClassifier(client).classify("圆的面积"))

    assert result.source == SOURCE_FALLBACK
    assert result.subject == "general"
    assert "llm_unavailable" in result.fallback_reason


def test_empty_model_reply_falls_back() -> None:
    client = ScriptedLLMClient(error=LLMEmptyResponseError("空回答"))
    result = asyncio.run(ModelAssistedClassifier(client).classify("圆的面积"))

    assert result.source == SOURCE_FALLBACK
    assert "llm_empty_response" in result.fallback_reason


def test_cancellation_is_not_swallowed() -> None:
    """取消必须原样上抛，否则取消流程会卡住（和 SSE 那边同一个坑）。"""
    client = ScriptedLLMClient(error=asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(ModelAssistedClassifier(client).classify("圆的面积"))


@pytest.mark.parametrize("question", ["", "   "])
def test_blank_question_is_rejected(question: str) -> None:
    client = ScriptedLLMClient(reply=payload())

    with pytest.raises(EmptyQuestionError):
        asyncio.run(ModelAssistedClassifier(client).classify(question))

    assert client.calls == [], "空问题不该白白调用模型"


# ------------------------------------------------------------ 请求参数


def test_request_uses_strict_structured_output() -> None:
    client = ScriptedLLMClient(reply=payload())
    asyncio.run(ModelAssistedClassifier(client).classify("圆的面积"))

    message, options = client.calls[0]
    assert message == "学生问题：圆的面积"
    assert options is not None
    assert options.system_prompt == CLASSIFIER_SYSTEM_PROMPT
    assert options.request_json is True
    assert options.temperature == CLASSIFIER_TEMPERATURE
    assert options.max_tokens == CLASSIFIER_MAX_TOKENS


def test_prompt_lists_every_allowed_value() -> None:
    """词表改了提示词也要跟着改（提示词是从词表拼出来的，这条守着手抄）。"""
    for subject in SUBJECTS:
        assert subject in CLASSIFIER_SYSTEM_PROMPT
    for question_type in QUESTION_TYPES:
        assert question_type in CLASSIFIER_SYSTEM_PROMPT
