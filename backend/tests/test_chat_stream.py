"""`POST /api/chat/stream` 接口自动测试。

用脚本化的假客户端替换依赖，不依赖真实模型、真实网络或真实 API Key。

重点覆盖 V0.3 的验收项：

- SSE 事件顺序（`meta` → `delta`… → `done`）；
- 取消（用户点停止 / 客户端断开）不被吞成错误事件；
- 错误一定以 `error` 事件结束，且不会发 `done`；
- 思考内容不出现在任何事件里（含"客户端忘了过滤"的纵深防御场景）。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.chat import _stream_events
from app.llm.base import LLMClient, LLMReply, LLMStreamDelta
from app.llm.errors import (
    LLMUnavailableError,
    LLMUpstreamCancelledError,
    LLMUpstreamError,
)
from app.llm.provider import get_llm_client

MODEL = "Qwen3.5-4B-Q4_K_M"
STREAM_PATH = "/api/chat/stream"


class ScriptedLLMClient(LLMClient):
    """按脚本产出增量的假客户端。

    - `script`：字符串（当作正文增量）或 `LLMStreamDelta`；
    - `error` + `error_after=None`：还没产出任何增量就报错（模拟连不上）；
    - `error` + `error_after=n`：产出 n 个增量后报错（模拟中途断流）。

    V0.6.6 起，教学链路（分类 / 回合判定 / 评估）与生成共用同一个客户端。
    它们的辅助调用都带 `request_json=True`，本假客户端一律回一个**空回答**
    （分类器等拿不到 JSON，走安全兜底），并单独记进 `auxiliary`；
    只有真正的生成调用才进 `received`——这个列表与 V0.3/V0.4 时同义。
    """

    provider = "local"
    model_name = MODEL

    def __init__(
        self,
        script: tuple[Any, ...] = (),
        *,
        error: Exception | None = None,
        error_after: int | None = None,
    ) -> None:
        self._script = [
            LLMStreamDelta(text=item) if isinstance(item, str) else item
            for item in script
        ]
        self._error = error
        self._error_after = error_after
        self.received: list[str] = []
        self.auxiliary: list[str] = []
        self.finished = False
        self.closed = False

    @staticmethod
    def _is_auxiliary(options: object) -> bool:
        """教学链路的辅助调用一律带 `request_json=True`；生成长回答不带。"""
        return bool(getattr(options, "request_json", False))

    async def chat(self, message: str, *, options: object = None) -> LLMReply:
        if self._is_auxiliary(options):
            # 教学链路的辅助调用：回一个空回答，让上层安全兜底
            self.auxiliary.append(message)
            return LLMReply(reply="", provider=self.provider, model=MODEL)
        # 流式测试里生成走 astream()；生成若走了 chat() 说明链路接错了
        raise AssertionError("流式测试不应调用 chat() 生成回答")

    def astream(
        self, message: str, *, options: object = None
    ) -> AsyncIterator[LLMStreamDelta]:
        async def _generate() -> AsyncIterator[LLMStreamDelta]:
            self.received.append(message)
            try:
                if self._error is not None and self._error_after is None:
                    raise self._error
                for index, delta in enumerate(self._script):
                    if self._error is not None and index == self._error_after:
                        raise self._error
                    yield delta
                if self._error is not None and self._error_after == len(self._script):
                    raise self._error
            finally:
                self.finished = True

        return _generate()

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture()
def install_fake_client(client: TestClient):
    """把 `get_llm_client` 依赖换成假实现，并在用例结束后恢复。"""

    def _install(fake: ScriptedLLMClient) -> ScriptedLLMClient:
        async def _override() -> AsyncIterator[LLMClient]:
            try:
                yield fake
            finally:
                await fake.aclose()

        client.app.dependency_overrides[get_llm_client] = _override
        return fake

    yield _install
    client.app.dependency_overrides.clear()


def parse_sse(body: str) -> list[tuple[str, dict]]:
    """把 SSE 响应体解析成 `[(事件名, data)]`。"""
    events: list[tuple[str, dict]] = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        name = ""
        data = ""
        for line in block.split("\n"):
            if line.startswith("event:"):
                name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data = line[len("data:") :].strip()
        events.append((name, json.loads(data) if data else {}))
    return events


def stream_events(client: TestClient, message: str = "1+1=?") -> list[tuple[str, dict]]:
    response = client.post(STREAM_PATH, json={"message": message})
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


def event_names(events: list[tuple[str, dict]]) -> list[str]:
    return [name for name, _ in events]


def payloads(events: list[tuple[str, dict]], name: str) -> list[dict]:
    return [data for event, data in events if event == name]


def answer_text(events: list[tuple[str, dict]]) -> str:
    return "".join(data["text"] for data in payloads(events, "delta"))


# ------------------------------------------------------------- 事件名与顺序


def test_only_the_four_defined_events_are_used(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(ScriptedLLMClient(("好", LLMStreamDelta(finish_reason="stop"))))

    events = stream_events(client)

    assert set(event_names(events)) <= {"meta", "delta", "done", "error"}


def test_event_order_is_meta_delta_then_done(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(
        ScriptedLLMClient(("勾股", "定理", LLMStreamDelta(finish_reason="stop")))
    )

    events = stream_events(client)

    assert event_names(events) == ["meta", "delta", "delta", "done"]


def test_meta_is_the_first_event_and_carries_provider_and_model(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(ScriptedLLMClient(("好", LLMStreamDelta(finish_reason="stop"))))

    response = client.post(STREAM_PATH, json={"message": "hi"})
    events = parse_sse(response.text)

    assert event_names(events)[0] == "meta"
    meta = payloads(events, "meta")[0]
    assert meta["provider"] == "local"
    assert meta["model"] == MODEL
    assert meta["request_id"] == response.headers["X-Request-ID"]


def test_delta_text_reassembles_into_the_full_answer(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(
        ScriptedLLMClient(("结论：", "1 + 1 = ", "2", LLMStreamDelta(finish_reason="stop")))
    )

    events = stream_events(client)

    assert answer_text(events) == "结论：1 + 1 = 2"


def test_done_reports_char_count_finish_reason_and_elapsed(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(ScriptedLLMClient(("一二三", LLMStreamDelta(finish_reason="stop"))))

    events = stream_events(client)

    done = payloads(events, "done")[0]
    assert done["chars"] == len(answer_text(events)) == 3
    assert done["finish_reason"] == "stop"
    assert isinstance(done["elapsed_ms"], int)
    assert done["elapsed_ms"] >= 0


def test_finish_reason_length_is_passed_through(
    client: TestClient, install_fake_client
) -> None:
    """被 max_tokens 截断时要让前端知道，不能假装回答完整。"""
    install_fake_client(
        ScriptedLLMClient(("半截回答", LLMStreamDelta(finish_reason="length")))
    )

    events = stream_events(client)

    assert payloads(events, "done")[0]["finish_reason"] == "length"


def test_response_is_marked_as_sse_and_not_cacheable(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(ScriptedLLMClient(("好", LLMStreamDelta(finish_reason="stop"))))

    response = client.post(STREAM_PATH, json={"message": "hi"})

    assert response.headers["content-type"].startswith("text/event-stream")
    assert "no-cache" in response.headers["cache-control"]


def test_only_the_current_turn_is_sent_to_the_model(
    client: TestClient, install_fake_client
) -> None:
    """不带 session_id 时两轮之间互不相干：模型只看到当前这一轮。

    V0.6.6 起发给模型的已经不是裸消息（外面还有教学 Prompt 的脚手架），
    但**换了新题不带旧题上下文**这条语义必须仍然成立，所以断言放在
    "这一轮的话在里面、上一轮的话不在里面"。
    """
    fake = install_fake_client(ScriptedLLMClient(("好", LLMStreamDelta(finish_reason="stop"))))

    stream_events(client, "第一个问题")
    stream_events(client, "第二个问题")

    assert len(fake.received) == 2
    first, second = fake.received
    assert "第一个问题" in first
    assert "第二个问题" in second
    assert "第一个问题" not in second, "没带 session_id 就不该把上一轮当成历史"


def test_message_is_trimmed_before_streaming(
    client: TestClient, install_fake_client
) -> None:
    fake = install_fake_client(ScriptedLLMClient(("好", LLMStreamDelta(finish_reason="stop"))))

    stream_events(client, "  你好  ")

    assert len(fake.received) == 1
    assert "你好" in fake.received[0]
    assert "  你好  " not in fake.received[0], "首尾空白必须在校验阶段就 trimming 掉"


def test_client_is_closed_after_the_stream(
    client: TestClient, install_fake_client
) -> None:
    fake = install_fake_client(ScriptedLLMClient(("好", LLMStreamDelta(finish_reason="stop"))))

    stream_events(client)

    assert fake.closed is True


# ------------------------------------------------------------- 思考内容


def test_reasoning_content_never_appears_in_any_event(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(
        ScriptedLLMClient(
            (
                LLMStreamDelta(text="答案是 2"),
                LLMStreamDelta(finish_reason="stop"),
            )
        )
    )

    response = client.post(STREAM_PATH, json={"message": "1+1=?"})

    assert "reasoning" not in response.text
    assert "<think" not in response.text


def test_think_block_from_a_leaky_client_is_still_filtered(
    client: TestClient, install_fake_client
) -> None:
    """纵深防御：即使客户端忘了过滤，SSE 输出层也必须干净。"""
    install_fake_client(
        ScriptedLLMClient(
            (
                "<think>我先偷偷想一下</think>答案是 2",
                LLMStreamDelta(finish_reason="stop"),
            )
        )
    )

    response = client.post(STREAM_PATH, json={"message": "1+1=?"})
    events = parse_sse(response.text)

    assert "偷偷" not in response.text
    assert answer_text(events) == "答案是 2"


def test_think_block_split_across_deltas_is_filtered_at_the_route(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(
        ScriptedLLMClient(
            (
                "开头<thi",
                "nk>不能给学生看到</thi",
                "nk>结尾",
                LLMStreamDelta(finish_reason="stop"),
            )
        )
    )

    events = stream_events(client)

    assert answer_text(events) == "开头结尾"


def test_unclosed_think_block_does_not_reach_the_frontend(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(
        ScriptedLLMClient(("正常开头<think>跑偏了", "越来越远", LLMStreamDelta(finish_reason="stop")))
    )

    events = stream_events(client)

    assert answer_text(events) == "正常开头"


# ------------------------------------------------------------- 错误路径


def test_upstream_failure_emits_error_and_no_done(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(
        ScriptedLLMClient(
            ("半截回答",),
            error=LLMUpstreamCancelledError(
                "本地模型服务在回答未结束时中断了连接",
                details={"endpoint": "http://127.0.0.1:8080/v1/chat/completions"},
            ),
            error_after=1,
        )
    )

    events = stream_events(client)

    assert event_names(events) == ["meta", "delta", "error"]
    error = payloads(events, "error")[0]
    assert error["code"] == "llm_upstream_cancelled"
    assert "中断" in error["message"]
    assert "done" not in event_names(events)


def test_connection_failure_emits_error_without_meta(
    client: TestClient, install_fake_client
) -> None:
    """连不上时不应该先发 meta：meta 的语义是"上游已连上并开始生成"。"""
    install_fake_client(
        ScriptedLLMClient(
            error=LLMUnavailableError(
                "无法连接本地模型服务，请确认 llama-server 已启动",
                details={"endpoint": "http://127.0.0.1:8080/v1/chat/completions"},
            )
        )
    )

    events = stream_events(client)

    assert event_names(events) == ["error"]
    error = payloads(events, "error")[0]
    assert error["code"] == "llm_unavailable"
    assert "llama-server" in error["message"]
    assert error["details"]["endpoint"].endswith("/chat/completions")


def test_error_event_carries_the_request_id(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(
        ScriptedLLMClient(error=LLMUpstreamError("上游返回 HTTP 500"))
    )

    response = client.post(STREAM_PATH, json={"message": "hi"})
    error = payloads(parse_sse(response.text), "error")[0]

    assert error["request_id"] == response.headers["X-Request-ID"]


def test_empty_answer_emits_error_instead_of_done(
    client: TestClient, install_fake_client
) -> None:
    """模型一个字都没给（例如整段被思考吃掉）不能算成功。"""
    install_fake_client(
        ScriptedLLMClient((LLMStreamDelta(finish_reason="stop"),))
    )

    events = stream_events(client)

    assert event_names(events) == ["meta", "error"]
    assert payloads(events, "error")[0]["code"] == "llm_empty_response"


def test_unexpected_exception_becomes_internal_error_event(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(ScriptedLLMClient(error=RuntimeError("谁也没想到")))

    events = stream_events(client)

    assert event_names(events) == ["error"]
    assert payloads(events, "error")[0]["code"] == "internal_error"


# ------------------------------------------------------------- 取消


def test_cancellation_propagates_and_emits_no_error_event(
    client: TestClient, install_fake_client
) -> None:
    """用户点「停止生成」时 Starlette 会向生成器抛 CancelledError。

    必须原样抛出（不能吞掉、也不能翻译成 `error` 事件），否则取消流程会卡住。
    """
    fake = ScriptedLLMClient(("第一段", "第二段", "第三段"))

    async def _run() -> tuple[str, str]:
        stream = _stream_events(client=fake, message="hi", request_id="rid-cancel")
        meta = await stream.__anext__()
        delta = await stream.__anext__()
        with pytest.raises(asyncio.CancelledError):
            await stream.athrow(asyncio.CancelledError())
        return meta, delta

    meta, delta = asyncio.run(_run())

    assert "event: meta" in meta
    assert "event: delta" in delta
    assert "event: error" not in delta


def test_closing_the_stream_does_not_emit_an_error_event(
    client: TestClient, install_fake_client
) -> None:
    """客户端直接关掉连接（关页面）时同样不能补发 error 事件。"""
    fake = ScriptedLLMClient(("第一段", "第二段"))

    async def _run() -> None:
        stream = _stream_events(client=fake, message="hi", request_id="rid-close")
        await stream.__anext__()
        await stream.aclose()

    asyncio.run(_run())


def test_generator_finishes_normally_after_done(
    client: TestClient, install_fake_client
) -> None:
    fake = ScriptedLLMClient(("好", LLMStreamDelta(finish_reason="stop")))

    async def _run() -> list[str]:
        names: list[str] = []
        async for chunk in _stream_events(client=fake, message="hi", request_id="rid"):
            names.append(chunk.split("\n", 1)[0].removeprefix("event: "))
        return names

    assert asyncio.run(_run()) == ["meta", "delta", "done"]


# ------------------------------------------------------------- 入参校验与路由


@pytest.mark.parametrize("payload", [{}, {"message": ""}, {"message": "   "}])
def test_invalid_message_is_rejected_before_streaming(
    client: TestClient, install_fake_client, payload: dict
) -> None:
    fake = install_fake_client(ScriptedLLMClient(("好",)))

    response = client.post(STREAM_PATH, json=payload)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert fake.received == []


def test_too_long_message_is_rejected(client: TestClient, install_fake_client) -> None:
    install_fake_client(ScriptedLLMClient(("好",)))

    response = client.post(STREAM_PATH, json={"message": "很" * 4001})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_get_is_not_allowed_on_chat_stream(client: TestClient) -> None:
    response = client.get(STREAM_PATH)

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


def test_stream_route_does_not_shadow_the_plain_chat_route(
    client: TestClient, install_fake_client
) -> None:
    """新增流式接口不能影响 V0.2 的 `POST /api/chat`。"""

    class _OneShot(ScriptedLLMClient):
        async def chat(self, message: str, *, options: object = None) -> LLMReply:
            # 教学链路的辅助调用照旧交给基类（回空回答 → 安全兜底）
            if self._is_auxiliary(options):
                return await super().chat(message, options=options)
            self.received.append(message)
            return LLMReply(reply="2", provider=self.provider, model=MODEL)

    install_fake_client(_OneShot())

    response = client.post("/api/chat", json={"message": "1+1=?"})

    assert response.status_code == 200
    assert response.json()["reply"] == "2"
