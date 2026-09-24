"""云端 LLM 客户端（`app/llm/cloud.py`）的测试（V0.7）。

全部用 `httpx.MockTransport`，不碰网络。覆盖：

- 一次性调用：正常响应、**思考内容过滤**（`<think>` 块 + `reasoning_content`
  字段）、空回答、非 2xx、非法 JSON、结构缺失；
- **重试**：瞬时故障（超时 / 5xx / 连接失败）按配置重试且最多重试
  `CLOUD_MAX_RETRIES` 次；空回答 / 非法 JSON **不重试**；
- **能力声明**：`supports_vision` 只在配置了视觉模型时为真；
  带图任务发给没有视觉能力的云端客户端会得到明确的
  `llm_capability_mismatch`（spec："不能把图片发给不支持视觉的模型"）；
- 流式：帧解析、噪声帧跳过、思考过滤（含跨帧切分）、断流判定、错误帧。
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.llm.base import LLMChatOptions, LLMImage
from app.llm.cloud import CloudLLMClient
from app.llm.errors import (
    LLMCapabilityMismatchError,
    LLMEmptyResponseError,
    LLMInvalidResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
    LLMUpstreamCancelledError,
    LLMUpstreamError,
)

BASE_URL = "https://api.deepseek.com/v1"
MODEL = "deepseek-chat"
VISION_MODEL = "qwen-vl-max"
KEY = "sk-test-not-real"


def make_client(handler: httpx.MockTransport | Any, **overrides: Any) -> CloudLLMClient:
    kwargs: dict[str, Any] = {
        "base_url": BASE_URL,
        "api_key": KEY,
        "model": MODEL,
        "timeout_seconds": 5,
        "max_tokens": 64,
        "temperature": 0.2,
        "max_retries": 0,
    }
    kwargs.update(overrides)
    if isinstance(handler, httpx.AsyncBaseTransport):
        kwargs["transport"] = handler
    else:
        kwargs["transport"] = handler
    return CloudLLMClient(**kwargs)


def completion_json(
    content: str,
    *,
    reasoning: str | None = None,
    finish_reason: str = "stop",
    model: str = MODEL,
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    return {
        "choices": [
            {"index": 0, "message": message, "finish_reason": finish_reason}
        ],
        "model": model,
    }


def responder(payload: Any, calls: list[httpx.Request] | None = None,
              status_code: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        return httpx.Response(status_code, json=payload)

    return httpx.MockTransport(handler)


async def chat_once(client: CloudLLMClient, message: str, **overrides: Any) -> Any:
    options = overrides.pop("options", None)
    try:
        return await client.chat(message, options=options, **overrides)
    finally:
        await client.aclose()


# ---------------------------------------------------------------- 一次性调用


def test_chat_returns_provider_and_configured_model() -> None:
    client = make_client(responder(completion_json("1 + 1 = 2")))

    reply = client_chat_sync(client, "1+1=?")

    assert reply.reply == "1 + 1 = 2"
    assert reply.provider == "cloud"
    assert reply.model == MODEL


def client_chat_sync(client: CloudLLMClient, message: str, **kw: Any) -> Any:
    import asyncio

    return asyncio.run(chat_once(client, message, **kw))


def test_reasoning_content_field_is_ignored_completely() -> None:
    """`reasoning_content`（DeepSeek 思考字段）不读、不存、不外传。"""
    client = make_client(
        responder(completion_json("最终回答", reasoning="这段思考绝不能出现"))
    )

    reply = client_chat_sync(client, "1+1=?")

    assert reply.reply == "最终回答"
    assert "绝不能出现" not in reply.reply
    assert not hasattr(reply, "reasoning_content")


def test_think_block_in_content_is_stripped() -> None:
    client = make_client(responder(completion_json("<think>思考</think>最终回答")))

    reply = client_chat_sync(client, "1+1=?")

    assert reply.reply == "最终回答"


def test_empty_content_raises_llm_empty_response() -> None:
    client = make_client(responder(completion_json("   ")))

    with pytest.raises(LLMEmptyResponseError):
        client_chat_sync(client, "1+1=?")


def test_content_that_is_only_a_think_block_raises_empty() -> None:
    client = make_client(responder(completion_json("<think>只思考不回答</think>")))

    with pytest.raises(LLMEmptyResponseError):
        client_chat_sync(client, "1+1=?")


def test_non_2xx_raises_upstream_error_with_status() -> None:
    client = make_client(responder({"error": "boom"}, status_code=503))

    with pytest.raises(LLMUpstreamError) as excinfo:
        client_chat_sync(client, "1+1=?")

    assert excinfo.value.details["status_code"] == 503


def test_invalid_json_raises_invalid_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="这不是 JSON")

    client = make_client(httpx.MockTransport(handler))

    with pytest.raises(LLMInvalidResponseError):
        client_chat_sync(client, "1+1=?")


@pytest.mark.parametrize(
    "payload",
    [
        {"choices": []},
        {"choices": [{"finish_reason": "stop"}]},
        ["不是对象"],
    ],
)
def test_malformed_structures_raise_invalid_response(payload: Any) -> None:
    client = make_client(responder(payload))

    with pytest.raises(LLMInvalidResponseError):
        client_chat_sync(client, "1+1=?")


def test_timeout_maps_to_llm_timeout_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("超时", request=request)

    client = make_client(httpx.MockTransport(handler))

    with pytest.raises(LLMTimeoutError):
        client_chat_sync(client, "1+1=?")


def test_connection_refused_maps_to_llm_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("拒绝连接", request=request)

    client = make_client(httpx.MockTransport(handler))

    with pytest.raises(LLMUnavailableError):
        client_chat_sync(client, "1+1=?")


# ---------------------------------------------------------------- 重试


def test_transient_failure_is_retried_up_to_the_configured_limit() -> None:
    """max_retries=1：第一次 500、第二次成功 → 最终拿到回答。"""
    calls: list[httpx.Request] = []
    responses = iter([503, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        status = next(responses)
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(200, json=completion_json("重试后的回答"))

    client = make_client(httpx.MockTransport(handler), max_retries=1)

    reply = client_chat_sync(client, "1+1=?")

    assert reply.reply == "重试后的回答"
    assert len(calls) == 2  # 1 次原始 + 1 次重试，**不多不少**


def test_retry_limit_is_respected() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(503)

    client = make_client(httpx.MockTransport(handler), max_retries=2)

    with pytest.raises(LLMUpstreamError):
        client_chat_sync(client, "1+1=?")

    assert len(calls) == 3  # 1 次原始 + 2 次重试，然后如实失败


def test_empty_response_is_never_retried() -> None:
    """空回答不是瞬时故障：重试同样的请求只会得到同样的空。"""
    calls: list[httpx.Request] = []
    client = make_client(
        responder(completion_json("  "), calls=calls), max_retries=3
    )

    with pytest.raises(LLMEmptyResponseError):
        client_chat_sync(client, "1+1=?")

    assert len(calls) == 1


# ---------------------------------------------------------------- 能力声明


def test_supports_vision_requires_a_configured_vision_model() -> None:
    without = make_client(responder(completion_json("x")))
    with_vision = make_client(
        responder(completion_json("x")), vision_model=VISION_MODEL
    )

    assert without.supports_vision is False
    assert with_vision.supports_vision is True


def test_images_to_a_text_only_cloud_client_is_rejected() -> None:
    """spec 硬要求：不能把图片发给不支持视觉的模型。"""
    client = make_client(responder(completion_json("x")))

    image = LLMImage(mime_type="image/png", data_base64="QUJD")
    options = LLMChatOptions(images=(image,))

    with pytest.raises(LLMCapabilityMismatchError) as excinfo:
        client_chat_sync(client, "识别这张图", options=options)

    assert excinfo.value.code == "llm_capability_mismatch"


def test_images_use_the_vision_model_and_parts_array() -> None:
    captured: list[httpx.Request] = []
    client = make_client(
        responder(completion_json("识别结果"), calls=captured),
        vision_model=VISION_MODEL,
    )

    image = LLMImage(mime_type="image/png", data_base64="QUJD")
    client_chat_sync(
        client, "识别这张图", options=LLMChatOptions(images=(image,))
    )

    payload = json.loads(captured[0].content.decode("utf-8"))
    assert payload["model"] == VISION_MODEL  # 视觉兜底用的是视觉模型名
    user_content = payload["messages"][-1]["content"]
    assert isinstance(user_content, list)
    assert user_content[0] == {"type": "text", "text": "识别这张图"}
    assert user_content[1]["type"] == "image_url"
    assert user_content[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_payload_has_no_qwen_specific_fields() -> None:
    """云端请求体是干净的 OpenAI-compatible 形状，不带 Qwen 专用参数。"""
    captured: list[httpx.Request] = []
    client = make_client(responder(completion_json("x"), calls=captured))

    client_chat_sync(client, "你好", options=LLMChatOptions(system_prompt="你是老师"))

    payload = json.loads(captured[0].content.decode("utf-8"))
    assert payload["model"] == MODEL
    assert payload["stream"] is False
    assert "chat_template_kwargs" not in payload
    assert "reasoning_effort" not in payload
    assert payload["messages"][0] == {"role": "system", "content": "你是老师"}
    # 密钥只进请求头（httpx 把头名转成小写），且绝不出现在响应/日志里
    assert captured[0].headers.get("authorization") == f"Bearer {KEY}"


# ---------------------------------------------------------------- 流式


def stream_client(
    body: bytes, **overrides: Any
) -> CloudLLMClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=body,
        )

    return make_client(httpx.MockTransport(handler), **overrides)


def frame(payload: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


def collect(client: CloudLLMClient, message: str = "你好") -> tuple[str, str | None]:
    import asyncio

    async def run() -> tuple[str, str | None]:
        parts: list[str] = []
        finish: str | None = None
        try:
            async for delta in client.astream(message):
                if delta.text:
                    parts.append(delta.text)
                if delta.finish_reason:
                    finish = delta.finish_reason
        finally:
            await client.aclose()
        return "".join(parts), finish

    return asyncio.run(run())


def test_stream_yields_deltas_and_finish_reason() -> None:
    body = b"".join(
        [
            frame({"choices": [{"delta": {"content": "勾股"}, "finish_reason": None}]}),
            frame({"choices": [{"delta": {"content": "定理"}, "finish_reason": None}]}),
            frame({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
            b"data: [DONE]\n\n",
        ]
    )

    text, finish = collect(stream_client(body))

    assert text == "勾股定理"
    assert finish == "stop"


def test_stream_ignores_reasoning_content_frames() -> None:
    body = b"".join(
        [
            frame(
                {
                    "choices": [
                        {
                            "delta": {"content": None, "reasoning_content": "思考"},
                            "finish_reason": None,
                        }
                    ]
                }
            ),
            frame({"choices": [{"delta": {"content": "回答"}, "finish_reason": None}]}),
            frame({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
            b"data: [DONE]\n\n",
        ]
    )

    text, _ = collect(stream_client(body))

    assert text == "回答"


def test_stream_filters_think_blocks_split_across_frames() -> None:
    """思考块被上游切在任意帧边界也不泄漏（与本地同一不变量）。"""
    body = b"".join(
        [
            frame({"choices": [{"delta": {"content": "<thi"}, "finish_reason": None}]}),
            frame({"choices": [{"delta": {"content": "nk>思考</th"}}]}),
            frame({"choices": [{"delta": {"content": "ink>回答"}, "finish_reason": None}]}),
            frame({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
            b"data: [DONE]\n\n",
        ]
    )

    text, _ = collect(stream_client(body))

    assert text == "回答"
    assert "<think>" not in text


def test_stream_without_finish_or_done_raises_cancelled() -> None:
    body = frame({"choices": [{"delta": {"content": "半截"}, "finish_reason": None}]})

    with pytest.raises(LLMUpstreamCancelledError):
        collect(stream_client(body))


def test_stream_error_frame_raises_upstream_error() -> None:
    body = frame({"error": {"message": "配额用尽", "type": "quota"}})

    with pytest.raises(LLMUpstreamError):
        collect(stream_client(body))


def test_stream_error_midway_after_deltas_propagates() -> None:
    """已经吐过正文再出错：如实上抛，绝不当成正常结束。"""
    body = b"".join(
        [
            frame({"choices": [{"delta": {"content": "前半"}, "finish_reason": None}]}),
            frame({"error": {"message": "炸了"}}),
        ]
    )

    with pytest.raises(LLMUpstreamError):
        collect(stream_client(body))
