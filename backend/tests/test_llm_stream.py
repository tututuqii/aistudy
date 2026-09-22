"""`LocalLLMClient.astream()` 的自动测试。

用自建的流式传输层（`StreamingTransport`）在内存里回放 SSE 帧，不依赖真实
llama-server。相比 `httpx.MockTransport` 的整包响应，自建传输层能逐帧产出，
因此可以验证「增量是真流式」而不是「攒完再吐」——见
`test_first_text_delta_arrives_long_before_the_upstream_finishes`。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterable
from typing import Any

import httpx
import pytest

from app.llm.base import LLMStreamDelta
from app.llm.errors import (
    LLMInvalidResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
    LLMUpstreamCancelledError,
    LLMUpstreamError,
)
from app.llm.local import LocalLLMClient
from app.llm.reasoning import strip_reasoning

MODEL = "Qwen3.5-4B-Q4_K_M"

# ------------------------------------------------------------------ 帧构造


def frame(payload: Any) -> bytes:
    """把一帧 JSON 编码成 SSE 行。"""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


def role_frame() -> bytes:
    """实测 llama-server 的首帧：只有 role，content 为 null。"""
    return frame(
        {
            "choices": [
                {"index": 0, "delta": {"role": "assistant", "content": None}, "finish_reason": None}
            ],
            "object": "chat.completion.chunk",
        }
    )


def content_frame(text: str) -> bytes:
    return frame(
        {
            "choices": [
                {"index": 0, "delta": {"content": text}, "finish_reason": None}
            ],
            "object": "chat.completion.chunk",
        }
    )


def reasoning_frame(text: str) -> bytes:
    return frame(
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {"content": None, "reasoning_content": text},
                    "finish_reason": None,
                }
            ],
            "object": "chat.completion.chunk",
        }
    )


def finish_frame(reason: str = "stop") -> bytes:
    return frame(
        {
            "choices": [{"index": 0, "delta": {}, "finish_reason": reason}],
            "object": "chat.completion.chunk",
        }
    )


def done_frame() -> bytes:
    return b"data: [DONE]\n\n"


def raw_frame(text: str) -> bytes:
    """构造一个 data 字段不是合法 JSON 的噪声帧。"""
    return f"data: {text}\n\n".encode("utf-8")


def error_frame(message: str) -> bytes:
    return frame({"error": {"message": message, "type": "server_error"}})


# ------------------------------------------------------------------ 传输层


class _FrameStream(httpx.AsyncByteStream):
    """把预置帧逐条吐出的字节流，可在中途抛异常模拟上游断开。"""

    def __init__(self, transport: StreamingTransport) -> None:
        self._transport = transport

    async def __aiter__(self):  # type: ignore[override]
        for index, item in enumerate(self._transport.frames):
            if self._transport.fail_after == index:
                raise self._transport.make_failure()
            if self._transport.delay:
                await asyncio.sleep(self._transport.delay)
            self._transport.sent += 1
            yield item

    async def aclose(self) -> None:
        self._transport.stream_closed = True


class StreamingTransport(httpx.AsyncBaseTransport):
    """内存流式传输层。

    记录 `sent`（已吐出多少帧），供测试断言"消费到第一个增量时上游才吐了几帧"。
    """

    def __init__(
        self,
        frames: Iterable[bytes],
        *,
        delay: float = 0.0,
        status_code: int = 200,
        fail_after: int | None = None,
        fail_factory: Callable[[httpx.Request], BaseException] | None = None,
    ) -> None:
        self.frames = list(frames)
        self.delay = float(delay)
        self.status_code = status_code
        self.fail_after = fail_after
        self.fail_factory = fail_factory
        self.sent = 0
        self.stream_closed = False
        self.requests: list[httpx.Request] = []

    def make_failure(self) -> BaseException:
        request = self.requests[-1]
        if self.fail_factory is not None:
            return self.fail_factory(request)
        return httpx.RemoteProtocolError("上游提前关闭了连接", request=request)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(
            self.status_code,
            headers={"content-type": "text/event-stream"},
            stream=_FrameStream(self),
        )


class FailingTransport(httpx.AsyncBaseTransport):
    """连请求都发不出去时使用的传输层。"""

    def __init__(self, factory: Callable[[httpx.Request], BaseException]) -> None:
        self._factory = factory

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raise self._factory(request)


# ------------------------------------------------------------------ 工具


def make_client(transport: httpx.AsyncBaseTransport, **overrides: Any) -> LocalLLMClient:
    kwargs: dict[str, Any] = {
        "base_url": "http://127.0.0.1:8080/v1",
        "model": MODEL,
        "timeout_seconds": 5.0,
        "transport": transport,
    }
    kwargs.update(overrides)
    return LocalLLMClient(**kwargs)


def collect(client: LocalLLMClient, message: str = "hi") -> list[LLMStreamDelta]:
    async def _run() -> list[LLMStreamDelta]:
        return [delta async for delta in client.astream(message)]

    return asyncio.run(_run())


def text_of(deltas: list[LLMStreamDelta]) -> str:
    return "".join(delta.text for delta in deltas)


def finish_of(deltas: list[LLMStreamDelta]) -> str | None:
    reasons = [delta.finish_reason for delta in deltas if delta.finish_reason]
    return reasons[-1] if reasons else None


# ------------------------------------------------------------------ 正常路径


def test_stream_yields_answer_incrementally() -> None:
    transport = StreamingTransport(
        [role_frame(), content_frame("勾股"), content_frame("定理"), finish_frame("stop"), done_frame()]
    )

    deltas = collect(make_client(transport))

    assert text_of(deltas) == "勾股定理"
    assert finish_of(deltas) == "stop"


def test_role_only_first_frame_produces_no_delta() -> None:
    """实测首帧 content 为 null，不能因此产出一个空增量。"""
    transport = StreamingTransport([role_frame(), content_frame("2"), done_frame()])

    deltas = collect(make_client(transport))

    assert [delta.text for delta in deltas if delta.text] == ["2"]


def test_text_deltas_keep_upstream_order() -> None:
    transport = StreamingTransport(
        [role_frame()] + [content_frame(part) for part in ("一", "二", "三", "四")] + [done_frame()]
    )

    deltas = collect(make_client(transport))

    assert [delta.text for delta in deltas if delta.text] == ["一", "二", "三", "四"]


def test_finish_reason_length_is_reported() -> None:
    """被 max_tokens 截断时 finish_reason 是 length，上层要能区分。"""
    transport = StreamingTransport([content_frame("半截"), finish_frame("length"), done_frame()])

    deltas = collect(make_client(transport))

    assert finish_of(deltas) == "length"


def test_streaming_request_disables_reasoning_and_enables_stream() -> None:
    transport = StreamingTransport([content_frame("好"), done_frame()])
    client = make_client(transport, temperature=0.3, max_tokens=256)

    collect(client)

    body = json.loads(transport.requests[0].content.decode("utf-8"))
    assert body["stream"] is True
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["reasoning_effort"] == "none"
    assert body["temperature"] == 0.3
    assert body["max_tokens"] == 256
    assert body["model"] == MODEL
    assert transport.requests[0].url.path.endswith("/chat/completions")


def test_stream_sends_exactly_one_upstream_request() -> None:
    transport = StreamingTransport([content_frame("好"), done_frame()])

    collect(make_client(transport))

    assert len(transport.requests) == 1


def test_stream_closes_the_upstream_connection() -> None:
    transport = StreamingTransport([content_frame("好"), done_frame()])

    collect(make_client(transport))

    assert transport.stream_closed is True


def test_first_text_delta_arrives_long_before_the_upstream_finishes() -> None:
    """验收项「首个 delta 在完整回答结束前出现」的单元级证明。

    自建传输层是**按需拉动**的：只有在客户端要下一帧时才会吐出下一帧。
    如果实现是"攒完整段再一次性返回"，消费到第一个增量时上游必然已经吐完所有帧。
    """
    transport = StreamingTransport(
        [
            role_frame(),
            content_frame("第一段"),
            content_frame("第二段"),
            content_frame("第三段"),
            finish_frame("stop"),
            done_frame(),
        ],
        delay=0.01,
    )
    client = make_client(transport)
    total_frames = len(transport.frames)

    async def _run() -> int | None:
        sent_at_first_text: int | None = None
        async for delta in client.astream("hi"):
            if sent_at_first_text is None and delta.text:
                sent_at_first_text = transport.sent
        return sent_at_first_text

    sent_at_first_text = asyncio.run(_run())

    assert sent_at_first_text is not None
    # 第二个帧就是第一段正文，此时最多只应该消费到第 2 帧
    assert sent_at_first_text <= 2, f"消费到首个增量时上游已吐 {sent_at_first_text} 帧"
    assert transport.sent == total_frames


def test_multibyte_text_is_not_mangled() -> None:
    transport = StreamingTransport(
        [content_frame("结论是 😀"), content_frame("很好\n\n下一行"), done_frame()]
    )

    deltas = collect(make_client(transport))

    assert text_of(deltas) == "结论是 😀很好\n\n下一行"


# ------------------------------------------------------------------ 思考内容


def test_reasoning_content_never_reaches_the_stream() -> None:
    transport = StreamingTransport(
        [
            role_frame(),
            reasoning_frame("我先想想"),
            reasoning_frame("……"),
            content_frame("答案是 2"),
            finish_frame("stop"),
            done_frame(),
        ]
    )

    deltas = collect(make_client(transport))
    text = text_of(deltas)

    assert text == "答案是 2"
    assert "想想" not in text
    assert not any("reasoning" in str(delta) for delta in deltas)


def test_think_block_split_across_upstream_frames_is_filtered() -> None:
    """标签被上游切成多帧时也不能漏。"""
    transport = StreamingTransport(
        [
            content_frame("开头<thi"),
            content_frame("nk>这里是思考"),
            content_frame("内容</thi"),
            content_frame("nk>结尾"),
            finish_frame("stop"),
            done_frame(),
        ]
    )

    deltas = collect(make_client(transport))
    text = text_of(deltas)

    assert text == "开头结尾"
    assert "思考" not in text


def test_every_frame_is_filtered_consistently_with_batch_filtering() -> None:
    """逐帧过滤的拼接结果，必须等于对完整回答做整段过滤的结果。"""
    whole = "答案是 2。<think>这里被我藏起来了</think>还需要步骤吗？"
    parts = [whole[index : index + 3] for index in range(0, len(whole), 3)]
    transport = StreamingTransport(
        [content_frame(part) for part in parts] + [finish_frame("stop"), done_frame()]
    )

    text = text_of(collect(make_client(transport)))

    assert text == strip_reasoning(whole)


def test_unclosed_think_block_swallows_the_rest_of_the_stream() -> None:
    transport = StreamingTransport(
        [content_frame("前面正常<think>后面全在思考"), content_frame("还是思考"), done_frame()]
    )

    deltas = collect(make_client(transport))

    assert text_of(deltas) == "前面正常"


def test_empty_answer_streams_no_text() -> None:
    transport = StreamingTransport([role_frame(), finish_frame("stop"), done_frame()])

    deltas = collect(make_client(transport))

    assert text_of(deltas) == ""
    assert finish_of(deltas) == "stop"


# ------------------------------------------------------------------ 错误路径


def test_missing_finish_marker_raises_upstream_cancelled() -> None:
    """既没有 finish_reason 也没有 [DONE]，说明上游中途断了。"""
    transport = StreamingTransport([content_frame("半截回答")])
    client = make_client(transport)

    deltas: list[LLMStreamDelta] = []

    async def _run() -> None:
        async for delta in client.astream("hi"):
            deltas.append(delta)

    with pytest.raises(LLMUpstreamCancelledError) as excinfo:
        asyncio.run(_run())

    assert text_of(deltas) == "半截回答"
    assert "中断" in excinfo.value.message
    assert excinfo.value.details["reply_chars"] == 4


def test_upstream_protocol_error_mid_stream_raises_upstream_cancelled() -> None:
    transport = StreamingTransport(
        [content_frame("已出一半"), content_frame("这一帧永远到不了")],
        fail_after=1,
        fail_factory=lambda request: httpx.RemoteProtocolError("断了", request=request),
    )

    with pytest.raises(LLMUpstreamCancelledError) as excinfo:
        collect(make_client(transport))

    assert excinfo.value.details["reason"] == "RemoteProtocolError"


def test_connect_error_raises_unavailable() -> None:
    transport = FailingTransport(
        lambda request: httpx.ConnectError("拒绝连接", request=request)
    )

    with pytest.raises(LLMUnavailableError) as excinfo:
        collect(make_client(transport))

    assert excinfo.value.details["endpoint"].endswith("/chat/completions")


def test_read_timeout_raises_timeout() -> None:
    transport = FailingTransport(lambda request: httpx.ReadTimeout("超时", request=request))

    with pytest.raises(LLMTimeoutError) as excinfo:
        collect(make_client(transport, timeout_seconds=7.0))

    assert excinfo.value.details["timeout_seconds"] == 7.0


def test_non_2xx_raises_upstream_error_with_body_snippet() -> None:
    transport = StreamingTransport(
        [b'{"error":"model not loaded"}'],
        status_code=503,
    )

    with pytest.raises(LLMUpstreamError) as excinfo:
        collect(make_client(transport))

    assert excinfo.value.details["status_code"] == 503
    assert "model not loaded" in excinfo.value.details["body"]


def test_error_object_inside_stream_raises_upstream_error() -> None:
    transport = StreamingTransport([content_frame("开始"), error_frame("模型崩了")])

    with pytest.raises(LLMUpstreamError) as excinfo:
        collect(make_client(transport))

    assert "模型崩了" in excinfo.value.details["error"]


def test_a_few_unparsable_frames_are_skipped() -> None:
    transport = StreamingTransport(
        [raw_frame("{坏帧"), content_frame("正文还能出来"), raw_frame("又是坏帧"), done_frame()]
    )

    deltas = collect(make_client(transport))

    assert text_of(deltas) == "正文还能出来"


def test_too_many_unparsable_frames_raise_invalid_response() -> None:
    transport = StreamingTransport([raw_frame("{坏帧") for _ in range(6)])

    with pytest.raises(LLMInvalidResponseError) as excinfo:
        collect(make_client(transport))

    assert excinfo.value.details["unparsable"] == 4


def test_blank_lines_and_sse_comments_are_ignored() -> None:
    transport = StreamingTransport(
        [b"\n", b": keep-alive\n\n", content_frame("正文"), b"\n", done_frame()]
    )

    deltas = collect(make_client(transport))

    assert text_of(deltas) == "正文"


def test_aclose_is_idempotent_after_streaming() -> None:
    transport = StreamingTransport([content_frame("好"), done_frame()])
    client = make_client(transport)

    async def _run() -> None:
        async for _ in client.astream("hi"):
            pass
        await client.aclose()
        await client.aclose()

    asyncio.run(_run())
