"""视觉提取器的测试（V0.6.7）。

对应 spec 的"通过 llama-server 的多模态请求调用 Qwen3.5-4B"与
"视觉提取使用非思考模式并返回受校验的结构化对象"。

用假客户端把"提取器到底向上游发了什么"钉住——图片有没有带、是不是强制 JSON、
温度是不是适合"照抄"、有没有开思考——这些都不需要真模型就能断言。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.llm.base import LLMChatOptions, LLMClient, LLMImage, LLMReply, LLMStreamDelta
from app.llm.errors import LLMTimeoutError, LLMUpstreamError
from app.vision.errors import InvalidExtractionError, VisionUnavailableError
from app.vision.extractor import (
    EXTRACTION_MAX_TOKENS,
    EXTRACTION_PROMPT,
    EXTRACTION_TEMPERATURE,
    LocalVisionExtractor,
    UnavailableVisionExtractor,
    VisionExtractor,
    build_vision_extractor,
    parse_extraction_payload,
)
from app.vision.models import DEFAULT_LOW_CONFIDENCE_THRESHOLD

VALID_PNG_BASE64 = "iVBORw0KGgo="


class RecordingClient(LLMClient):
    """记下每一次调用参数的假客户端。"""

    provider = "fake"
    model_name = "fake-model"

    def __init__(self, reply: str = "{}", error: Exception | None = None) -> None:
        self._reply = reply
        self._error = error
        self.calls: list[tuple[str, LLMChatOptions | None]] = []

    async def chat(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> LLMReply:
        self.calls.append((message, options))
        if self._error is not None:
            raise self._error
        return LLMReply(reply=self._reply, provider=self.provider, model=self.model_name)

    async def astream(  # type: ignore[override]
        self, message: str, *, options: LLMChatOptions | None = None
    ):
        raise NotImplementedError("提取器只用一次性调用")
        yield LLMStreamDelta()  # pragma: no cover


def an_image() -> LLMImage:
    return LLMImage(mime_type="image/png", data_base64=VALID_PNG_BASE64)


# --------------------------------------------------------------------- 请求形状


def test_extract_sends_the_image_and_forces_json_and_non_thinking() -> None:
    client = RecordingClient(
        '{"questions":[{"question_text":"2+2=?"}]}'
    )
    extractor = LocalVisionExtractor(client)

    asyncio.run(extractor.extract(an_image()))

    assert len(client.calls) == 1
    prompt, options = client.calls[0]
    assert prompt == EXTRACTION_PROMPT
    assert options is not None
    assert options.images == (an_image(),)
    assert options.request_json is True
    assert options.temperature == pytest.approx(EXTRACTION_TEMPERATURE)
    assert options.max_tokens == EXTRACTION_MAX_TOKENS
    # 非思考是客户端在请求体里保证的（chat_template_kwargs），
    # 提取器这一层不提供任何"要不要思考"的开关。
    assert not hasattr(options, "enable_thinking")


def test_hint_is_appended_to_the_prompt() -> None:
    client = RecordingClient("{}")
    extractor = LocalVisionExtractor(client)

    asyncio.run(extractor.extract(an_image(), hint="只分析第 2 题"))

    prompt, _ = client.calls[0]
    assert prompt.startswith(EXTRACTION_PROMPT)
    assert "只分析第 2 题" in prompt


def test_blank_hint_does_not_pollute_the_prompt() -> None:
    client = RecordingClient("{}")

    asyncio.run(LocalVisionExtractor(client).extract(an_image(), hint="   "))

    assert client.calls[0][0] == EXTRACTION_PROMPT


def test_prompt_names_every_required_field() -> None:
    """spec 列的结构字段必须在指令里逐条点名，否则模型没法照做。"""
    for field in (
        "questions",
        "question_text",
        "student_steps",
        "student_answer",
        "teacher_marks",
        "suspected_error_step",
        "error_type",
        "confidence",
    ):
        assert field in EXTRACTION_PROMPT


def test_prompt_forbids_rewriting_the_student_work() -> None:
    """这一步只要**如实转写**：模型看到错题会忍不住纠正，而纠错是引导阶段的事。"""
    assert "不要补全" in EXTRACTION_PROMPT
    assert "不要推理" in EXTRACTION_PROMPT
    assert "改正" in EXTRACTION_PROMPT
    assert "最早" in EXTRACTION_PROMPT


# --------------------------------------------------------------------- 解析结果


def test_extract_parses_a_reply() -> None:
    client = RecordingClient(
        '{"questions":[{"question_text":"3x=12","student_answer":"x=4",'
        '"student_steps":["3x=12","x=4"],"confidence":0.8}]}'
    )

    result = asyncio.run(LocalVisionExtractor(client).extract(an_image()))

    assert len(result.questions) == 1
    assert result.questions[0].question_text == "3x=12"
    assert result.questions[0].student_steps == ("3x=12", "x=4")
    assert result.source == "vision_extraction"


def test_low_confidence_threshold_flows_into_the_result() -> None:
    client = RecordingClient('{"questions":[{"question_text":"A","confidence":0.3}]}')

    result = asyncio.run(
        LocalVisionExtractor(client, low_confidence_threshold=0.5).extract(an_image())
    )

    assert result.low_confidence_threshold == pytest.approx(0.5)
    assert result.low_confidence_indexes == (0,)


def test_default_threshold_is_used_when_not_configured() -> None:
    client = RecordingClient('{"questions":[{"question_text":"A","confidence":0.3}]}')

    result = asyncio.run(LocalVisionExtractor(client).extract(an_image()))

    assert result.low_confidence_threshold == pytest.approx(
        DEFAULT_LOW_CONFIDENCE_THRESHOLD
    )


def test_empty_reply_reports_a_clear_reason() -> None:
    """"识别结果为空"要能被前端翻译成"需要重新上传或人工确认"。"""
    client = RecordingClient("")

    with pytest.raises(InvalidExtractionError) as excinfo:
        asyncio.run(LocalVisionExtractor(client).extract(an_image()))

    assert excinfo.value.details["reason"] == "empty_payload"
    assert "重新上传" in excinfo.value.message


@pytest.mark.parametrize("bad", ["这不是 JSON", "{不完整", "```json\n{oops\n```"])
def test_invalid_json_reports_a_clear_reason(bad: str) -> None:
    client = RecordingClient(bad)

    with pytest.raises(InvalidExtractionError) as excinfo:
        asyncio.run(LocalVisionExtractor(client).extract(an_image()))

    assert excinfo.value.details["reason"] == "invalid_json"


def test_upstream_errors_are_propagated() -> None:
    """模型不可用 / 超时是"这次没识别成"，要照抛让学生重试，不能被吞成空结果。"""
    for error in (LLMTimeoutError("超时了"), LLMUpstreamError("上游 500")):
        client = RecordingClient(error=error)

        with pytest.raises(type(error)):
            asyncio.run(LocalVisionExtractor(client).extract(an_image()))


def test_cancelled_error_is_not_swallowed() -> None:
    """客户端断开时不能吞掉取消信号。"""
    client = RecordingClient(error=asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(LocalVisionExtractor(client).extract(an_image()))


def test_extractor_never_logs_the_model_reply(caplog: Any) -> None:
    """回答正文可能含学生个人信息，日志里只许出现长度与题数。"""
    secret = "小明把 3x=12 写成了 x=3，家里电话是 13800000000"
    client = RecordingClient(
        '{"questions":[{"question_text":"' + secret + '","confidence":0.5}]}'
    )

    with caplog.at_level("INFO"):
        asyncio.run(LocalVisionExtractor(client).extract(an_image()))

    for record in caplog.records:
        assert secret not in record.getMessage()
        assert "13800000000" not in record.getMessage()


# --------------------------------------------------------------------- 解析函数


@pytest.mark.parametrize(
    "raw",
    [
        '{"questions":[]}',
        '{"questions":null}',
        "{}",
        "[]",
    ],
)
def test_empty_shapes_yield_an_empty_result(raw: str) -> None:
    """"没识别到题目"是结果不是错误：解析层不该抛。"""
    result = parse_extraction_payload(raw)

    assert result.is_empty is True


def test_top_level_array_is_accepted() -> None:
    """模型偶尔直接给一个数组，等价接受。"""
    result = parse_extraction_payload('[{"question_text":"1+1"}]')

    assert result.questions[0].question_text == "1+1"


@pytest.mark.parametrize("raw", ['"just a string"', "42", "true"])
def test_non_object_top_level_rejected(raw: str) -> None:
    with pytest.raises(InvalidExtractionError):
        parse_extraction_payload(raw)


def test_questions_not_an_array_rejected() -> None:
    with pytest.raises(InvalidExtractionError) as excinfo:
        parse_extraction_payload('{"questions":"一道题"}')

    assert excinfo.value.details["type"] == "str"


def test_non_object_member_rejected() -> None:
    """整次失败而不是"跳过坏题"：漏掉一道题是学生察觉不到的错误。"""
    with pytest.raises(InvalidExtractionError) as excinfo:
        parse_extraction_payload('{"questions":[{"question_text":"1+1"}, "第二题"]}')

    assert excinfo.value.details["index"] == 1


def test_code_fence_is_stripped() -> None:
    raw = '```json\n{"questions":[{"question_text":"1+1"}]}\n```'

    result = parse_extraction_payload(raw)

    assert result.questions[0].question_text == "1+1"


def test_missing_optional_fields_default_gracefully() -> None:
    """模型只给了题干时，其余字段按"没写"处理，不该整次失败。"""
    result = parse_extraction_payload('{"questions":[{"question_text":"1+1"}]}')

    question = result.questions[0]
    assert question.student_steps == ()
    assert question.student_answer == ""
    assert question.teacher_marks == ()
    assert question.confidence == 0.0


def test_source_can_be_overridden_for_stored_payloads() -> None:
    result = parse_extraction_payload(
        '{"questions":[{"question_text":"1+1"}]}', source="manual_correction"
    )

    assert result.source == "manual_correction"


# --------------------------------------------------------------------- 装配与占位


def test_build_vision_extractor_returns_local_when_enabled() -> None:
    extractor = build_vision_extractor(RecordingClient("{}"), enabled=True)

    assert isinstance(extractor, LocalVisionExtractor)
    assert extractor.name == "local_vision"


def test_build_vision_extractor_returns_unavailable_when_disabled() -> None:
    """关掉视觉能力时给的是一个**有语义的实现**，不是 `None`：
    上层永远只需要 `await extract(...)`，不必处理"提取器可能不存在"。"""
    extractor = build_vision_extractor(RecordingClient("{}"), enabled=False)

    assert isinstance(extractor, UnavailableVisionExtractor)
    assert isinstance(extractor, VisionExtractor)
    assert extractor.name == "unavailable"


def test_unavailable_extractor_raises_a_503_with_a_next_step() -> None:
    extractor = UnavailableVisionExtractor(reason="vision_disabled")

    with pytest.raises(VisionUnavailableError) as excinfo:
        asyncio.run(extractor.extract(an_image()))

    assert excinfo.value.status_code == 503
    assert excinfo.value.code == "vision_unavailable"
    assert excinfo.value.details["reason"] == "vision_disabled"
    # 提示里必须给出下一步动作，而不是只说"不可用"
    assert "重新上传" in excinfo.value.message
    assert "确认" in excinfo.value.message


def test_unavailable_extractor_never_calls_a_model() -> None:
    client = RecordingClient("{}")
    extractor = build_vision_extractor(client, enabled=False)

    with pytest.raises(VisionUnavailableError):
        asyncio.run(extractor.extract(an_image()))

    assert client.calls == []
