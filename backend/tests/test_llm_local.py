"""本地 llama-server 客户端自动测试。

全部使用 `httpx.MockTransport`，不启动真实模型、不访问网络。
覆盖：正常响应、思考内容过滤、以及连接失败 / 超时 / 非 2xx / 非法 JSON /
空回答 / 上游中断 / 上游取消等全部错误路径。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable

import httpx
import pytest

from app.llm.base import LLMChatOptions, LLMReply
from app.llm.errors import (
    LLMEmptyResponseError,
    LLMInvalidResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
    LLMUpstreamCancelledError,
    LLMUpstreamError,
)
from app.llm.local import LocalLLMClient, strip_reasoning

BASE_URL = "http://127.0.0.1:8080/v1"
MODEL = "Qwen3.5-4B-Q4_K_M"

Handler = Callable[[httpx.Request], httpx.Response]


async def chat_once(
    client: LocalLLMClient,
    message: str,
    *,
    options: LLMChatOptions | None = None,
) -> LLMReply:
    """在同一个事件循环里完成"问一次 + 关掉客户端"。"""
    try:
        return await client.chat(message, options=options)
    finally:
        await client.aclose()


def make_client(handler: Handler, **overrides: Any) -> LocalLLMClient:
    kwargs: dict[str, Any] = {
        "base_url": BASE_URL,
        "model": MODEL,
        "timeout_seconds": 5,
        "max_tokens": 64,
        "temperature": 0.2,
        "transport": httpx.MockTransport(handler),
    }
    kwargs.update(overrides)
    return LocalLLMClient(**kwargs)


def completion_json(
    content: str,
    *,
    reasoning: str | None = None,
    finish_reason: str = "stop",
    model: str = MODEL,
    drop_message: bool = False,
    text_field: str | None = None,
) -> dict[str, Any]:
    """构造一份 OpenAI-compatible 响应。"""
    if drop_message:
        first: dict[str, Any] = {"index": 0, "finish_reason": finish_reason}
        if text_field is not None:
            first["text"] = text_field
        return {"model": model, "choices": [first]}

    message: dict[str, Any] = {"role": "assistant", "content": content}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    return {
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
    }


def responder(payload: Any, captured: list[httpx.Request] | None = None,
              status_code: int = 200, raw_text: str | None = None) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(request)
        if raw_text is not None:
            return httpx.Response(status_code, text=raw_text)
        return httpx.Response(status_code, json=payload)

    return handler


def raiser(exc_factory: Callable[[httpx.Request], BaseException]) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc_factory(request)

    return handler


# ---------------------------------------------------------------- 正常路径


def test_normal_reply_returns_final_answer() -> None:
    client = make_client(responder(completion_json("1 + 1 = 2")))

    reply = asyncio.run(chat_once(client, "1+1=?"))

    assert reply.reply == "1 + 1 = 2"
    assert reply.provider == "local"
    assert reply.model == MODEL


def test_request_body_disables_reasoning_and_carries_config() -> None:
    captured: list[httpx.Request] = []
    client = make_client(responder(completion_json("好"), captured))

    asyncio.run(chat_once(client, "你好"))

    assert len(captured) == 1
    request = captured[0]
    assert request.url.path == "/v1/chat/completions"
    assert request.method == "POST"

    body = json.loads(request.content)
    assert body["model"] == MODEL
    assert body["messages"] == [{"role": "user", "content": "你好"}]
    assert body["stream"] is False
    assert body["max_tokens"] == 64
    assert body["temperature"] == 0.2
    # 关闭思考的两道请求参数，缺一不可
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["reasoning_effort"] == "none"


def test_model_name_is_the_configured_name_not_the_upstream_path() -> None:
    """llama-server 会在 model 字段回填模型文件路径，不能把它透给前端。"""
    payload = completion_json("好的", model=r"D:/AIstudy/llamaMODE/Qwen3.5-4B-Q4_K_M.gguf")
    client = make_client(responder(payload))

    reply = asyncio.run(chat_once(client, "hi"))

    assert reply.model == MODEL
    assert "llamaMODE" not in reply.model


def test_missing_upstream_model_still_reports_configured_name() -> None:
    payload = completion_json("好的")
    payload.pop("model")
    client = make_client(responder(payload))

    assert asyncio.run(chat_once(client, "hi")).model == MODEL


def test_api_key_is_only_sent_when_configured() -> None:
    captured: list[httpx.Request] = []
    client = make_client(responder(completion_json("好"), captured), api_key="sk-local-test")
    asyncio.run(chat_once(client, "hi"))
    assert captured[0].headers["Authorization"] == "Bearer sk-local-test"

    captured_again: list[httpx.Request] = []
    client = make_client(responder(completion_json("好"), captured_again))
    asyncio.run(chat_once(client, "hi"))
    assert "Authorization" not in captured_again[0].headers


# ------------------------------------------------- 可选覆盖项（V0.5）


def test_default_call_keeps_the_original_payload_shape() -> None:
    """不传 options 时请求体与 V0.2 完全一致（没有 system、没有 response_format）。"""
    client = make_client(responder(completion_json("好")))

    body = client.build_payload("你好")

    assert body["messages"] == [{"role": "user", "content": "你好"}]
    assert "response_format" not in body
    assert body["temperature"] == 0.2
    assert body["max_tokens"] == 64


def test_options_prepend_a_system_message() -> None:
    client = make_client(responder(completion_json("好")))

    body = client.build_payload(
        "圆的面积", options=LLMChatOptions(system_prompt="你是分类器")
    )

    assert body["messages"] == [
        {"role": "system", "content": "你是分类器"},
        {"role": "user", "content": "圆的面积"},
    ]


def test_blank_system_prompt_is_ignored() -> None:
    """空白系统指令等同于不加，避免上游收到一条空 content 的 system 消息。"""
    client = make_client(responder(completion_json("好")))

    body = client.build_payload("你好", options=LLMChatOptions(system_prompt="   "))

    assert body["messages"] == [{"role": "user", "content": "你好"}]


def test_options_can_request_strict_json_output() -> None:
    captured: list[httpx.Request] = []
    client = make_client(responder(completion_json('{"subject": "math"}'), captured))

    asyncio.run(
        chat_once(
            client, "圆的面积", options=LLMChatOptions(request_json=True)
        )
    )

    body = json.loads(captured[0].content)
    assert body["response_format"] == {"type": "json_object"}


def test_options_override_temperature_and_max_tokens() -> None:
    client = make_client(responder(completion_json("好")))

    body = client.build_payload(
        "圆的面积", options=LLMChatOptions(temperature=0.0, max_tokens=192)
    )

    assert body["temperature"] == 0.0
    assert body["max_tokens"] == 192


def test_options_do_not_touch_the_non_thinking_switches() -> None:
    """分类调用同样必须关掉思考内容——两道保险缺一不可。"""
    client = make_client(responder(completion_json("好")))

    body = client.build_payload(
        "圆的面积",
        options=LLMChatOptions(system_prompt="你是分类器", request_json=True),
    )

    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["reasoning_effort"] == "none"


def test_stream_payload_is_unaffected_by_options() -> None:
    """流式路径不接 options，请求体里不该出现 response_format。"""
    client = make_client(responder(completion_json("好")))

    body = client.build_payload("你好", stream=True)

    assert body["stream"] is True
    assert "response_format" not in body
    assert body["messages"] == [{"role": "user", "content": "你好"}]


def test_chat_once_with_options_returns_the_reply() -> None:
    client = make_client(responder(completion_json("好")))

    reply = asyncio.run(
        chat_once(client, "圆的面积", options=LLMChatOptions(request_json=True))
    )

    assert reply.reply == "好"


# ------------------------------------------------- 思考内容必须被丢弃


def test_reasoning_content_never_reaches_the_result() -> None:
    payload = completion_json(
        "1 + 1 = 2", reasoning="Thinking Process: 用户问了 1+1，这是秘密推理过程"
    )
    client = make_client(responder(payload))

    reply = asyncio.run(chat_once(client, "1+1=?"))

    assert reply.reply == "1 + 1 = 2"
    assert not hasattr(reply, "reasoning_content")
    assert "Thinking Process" not in reply.reply
    assert "Thinking Process" not in repr(reply)


def test_think_block_inside_content_is_stripped() -> None:
    client = make_client(responder(completion_json("<think>我在思考</think>1 + 1 = 2")))

    reply = asyncio.run(chat_once(client, "1+1=?"))

    assert reply.reply == "1 + 1 = 2"
    assert "<think" not in reply.reply


def test_thinking_tag_variant_is_stripped() -> None:
    client = make_client(
        responder(completion_json("<thinking>推理</thinking>答案是 2"))
    )

    assert asyncio.run(chat_once(client, "1+1=?")).reply == "答案是 2"


def test_uppercase_think_block_is_stripped() -> None:
    client = make_client(responder(completion_json("<THINK>推理</THINK>答案")))

    assert asyncio.run(chat_once(client, "q")).reply == "答案"


def test_content_that_is_only_a_think_block_is_an_empty_answer() -> None:
    client = make_client(responder(completion_json("<think>只有思考，没有回答</think>")))

    with pytest.raises(LLMEmptyResponseError) as excinfo:
        asyncio.run(chat_once(client, "q"))

    assert excinfo.value.code == "llm_empty_response"
    assert excinfo.value.status_code == 502


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", ""),
        ("   ", ""),
        ("没有思考", "没有思考"),
        ("<think>a</think>答案", "答案"),
        ("答案<think>a</think>", "答案"),
        ("<think>a</think>答案<think>b</think>", "答案"),
        ("<thinking>a</thinking>答案", "答案"),
        ("<think>没闭合", ""),
        ("<think>没闭合\n多行\n还在想", ""),
        ("<THINK>大写</THINK>答案", "答案"),
    ],
)
def test_strip_reasoning_table(raw: str, expected: str) -> None:
    assert strip_reasoning(raw) == expected


# ---------------------------------------------------------------- 错误路径


def test_empty_content_raises_empty_response() -> None:
    """实测过的真实故障：思考占满 max_tokens 时 content 会是空字符串。"""
    client = make_client(
        responder(completion_json("", finish_reason="length",
                                  reasoning="Thinking Process: 还没想完就被截断了"))
    )

    with pytest.raises(LLMEmptyResponseError) as excinfo:
        asyncio.run(chat_once(client, "q"))

    assert excinfo.value.code == "llm_empty_response"
    assert excinfo.value.details["reason"] == "空内容"


@pytest.mark.parametrize("content", ["   ", "\n", "\t\t", "\n\n\n", " \t\n "])
def test_whitespace_only_content_raises_empty_response(content: str) -> None:
    """只回了空白 / 换行同样不算回答（V0.4：0 条内容不保存）。

    内容在 `strip_reasoning()` 里就会被 strip 成空串，所以这里走到的是同一条
    「空回答」分支；这条用例守的是「空白内容不会被当成有效回答返回」——
    一旦成立，它就既不会显示给学生，也不会被写进学习记录。
    """
    client = make_client(responder(completion_json(content)))

    with pytest.raises(LLMEmptyResponseError) as excinfo:
        asyncio.run(chat_once(client, "q"))

    assert excinfo.value.code == "llm_empty_response"
    assert excinfo.value.status_code == 502
    assert excinfo.value.details["reason"] == "空内容"


def test_padding_around_real_content_is_trimmed_by_the_client() -> None:
    """正文首尾的空白会被去掉，中间的内容一个字都不能动。"""
    client = make_client(responder(completion_json("  答案  ")))

    assert asyncio.run(chat_once(client, "q")).reply == "答案"


def test_think_block_with_blank_padding_is_still_an_empty_answer() -> None:
    """思考块之外只剩空白 → 依然是空回答，不会被当成有效回答传出去。"""
    client = make_client(responder(completion_json("  \n<think>只想了一半</think>\n  ")))

    with pytest.raises(LLMEmptyResponseError) as excinfo:
        asyncio.run(chat_once(client, "q"))

    assert excinfo.value.code == "llm_empty_response"
    assert excinfo.value.details["reason"] == "内容全部是思考块"


def test_connect_error_raises_unavailable() -> None:
    client = make_client(raiser(lambda req: httpx.ConnectError("连接被拒绝", request=req)))

    with pytest.raises(LLMUnavailableError) as excinfo:
        asyncio.run(chat_once(client, "q"))

    assert excinfo.value.code == "llm_unavailable"
    assert excinfo.value.status_code == 503
    assert excinfo.value.details["endpoint"] == f"{BASE_URL}/chat/completions"
    assert excinfo.value.details["reason"] == "ConnectError"


def test_read_timeout_raises_timeout() -> None:
    client = make_client(raiser(lambda req: httpx.ReadTimeout("读超时", request=req)))

    with pytest.raises(LLMTimeoutError) as excinfo:
        asyncio.run(chat_once(client, "q"))

    assert excinfo.value.code == "llm_timeout"
    assert excinfo.value.status_code == 504
    assert excinfo.value.details["timeout_seconds"] == 5


def test_connect_timeout_raises_timeout() -> None:
    client = make_client(
        raiser(lambda req: httpx.ConnectTimeout("连接超时", request=req))
    )

    with pytest.raises(LLMTimeoutError):
        asyncio.run(chat_once(client, "q"))


def test_remote_protocol_error_raises_upstream_cancelled() -> None:
    client = make_client(
        raiser(lambda req: httpx.RemoteProtocolError("上游提前关闭", request=req))
    )

    with pytest.raises(LLMUpstreamCancelledError) as excinfo:
        asyncio.run(chat_once(client, "q"))

    assert excinfo.value.code == "llm_upstream_cancelled"
    assert excinfo.value.status_code == 502


def test_read_error_raises_unavailable() -> None:
    client = make_client(raiser(lambda req: httpx.ReadError("连接中断", request=req)))

    with pytest.raises(LLMUnavailableError):
        asyncio.run(chat_once(client, "q"))


def test_non_2xx_raises_upstream_error_with_body_snippet() -> None:
    client = make_client(
        responder(None, status_code=500, raw_text='{"error":"model failed to load"}')
    )

    with pytest.raises(LLMUpstreamError) as excinfo:
        asyncio.run(chat_once(client, "q"))

    assert excinfo.value.code == "llm_upstream_error"
    assert excinfo.value.status_code == 502
    assert excinfo.value.details["status_code"] == 500
    assert "model failed to load" in excinfo.value.details["body"]


def test_long_error_body_is_truncated() -> None:
    client = make_client(responder(None, status_code=503, raw_text="x" * 5000))

    with pytest.raises(LLMUpstreamError) as excinfo:
        asyncio.run(chat_once(client, "q"))

    body = excinfo.value.details["body"]
    assert len(body) == 501 and body.endswith("…")


def test_invalid_json_raises_invalid_response() -> None:
    client = make_client(responder(None, raw_text="<html>not json</html>"))

    with pytest.raises(LLMInvalidResponseError) as excinfo:
        asyncio.run(chat_once(client, "q"))

    assert excinfo.value.code == "llm_invalid_response"
    assert excinfo.value.status_code == 502


def test_missing_choices_raises_invalid_response() -> None:
    client = make_client(responder({"model": MODEL}))

    with pytest.raises(LLMInvalidResponseError):
        asyncio.run(chat_once(client, "q"))


def test_empty_choices_raises_invalid_response() -> None:
    client = make_client(responder({"model": MODEL, "choices": []}))

    with pytest.raises(LLMInvalidResponseError):
        asyncio.run(chat_once(client, "q"))


def test_top_level_not_object_raises_invalid_response() -> None:
    client = make_client(responder([1, 2, 3]))

    with pytest.raises(LLMInvalidResponseError) as excinfo:
        asyncio.run(chat_once(client, "q"))

    assert excinfo.value.details["type"] == "list"


def test_missing_message_raises_invalid_response() -> None:
    client = make_client(responder(completion_json("", drop_message=True)))

    with pytest.raises(LLMInvalidResponseError):
        asyncio.run(chat_once(client, "q"))


def test_content_not_string_raises_invalid_response() -> None:
    payload = {
        "model": MODEL,
        "choices": [{"message": {"role": "assistant", "content": ["a", "b"]}}],
    }
    client = make_client(responder(payload))

    with pytest.raises(LLMInvalidResponseError) as excinfo:
        asyncio.run(chat_once(client, "q"))

    assert excinfo.value.details["type"] == "list"


def test_upstream_cancellation_propagates_untouched() -> None:
    """真正的任务取消必须原样抛出，不能被包装成业务错误。"""
    client = make_client(raiser(lambda req: asyncio.CancelledError()))

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(chat_once(client, "q"))


# ---------------------------------------------------------------- 其他


def test_non_chat_text_field_is_accepted() -> None:
    client = make_client(responder(completion_json("", drop_message=True, text_field="答案")))

    assert asyncio.run(chat_once(client, "q")).reply == "答案"


def test_aclose_is_idempotent() -> None:
    client = make_client(responder(completion_json("好")))

    async def close_twice() -> None:
        await client.aclose()
        await client.aclose()

    asyncio.run(close_twice())
