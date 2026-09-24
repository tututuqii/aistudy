"""带云端兜底的组合客户端（`app/llm/fallback.py`）的测试（V0.7）。

对应 spec 测试要求："使用 Mock 覆盖本地成功、本地失败后云端成功、
两端都失败、视觉能力不匹配、调用上限、禁用云端和循环保护"，
外加流式兜底的两条边界（首个增量之前 / 之后失败）。

全部 Mock，不碰网络。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.llm.base import LLMChatOptions, LLMClient, LLMImage, LLMReply, LLMStreamDelta
from app.llm.errors import (
    LLMDailyLimitError,
    LLMError,
    LLMFallbackExhaustedError,
    LLMTimeoutError,
)
from app.llm.fallback import (
    RoutingLLMClient,
    current_fallback_context,
    reset_fallback_context,
    set_fallback_context,
)
from app.llm.router import ModelRouter, RouteProvider


class FakeEngine(LLMClient):
    """可编排行为的假引擎：回答 / 抛错 / 流式脚本。"""

    def __init__(
        self,
        *,
        provider: str,
        model: str,
        reply: str = "回答",
        chat_error: LLMError | None = None,
        stream_script: list[Any] | None = None,
        supports_vision: bool = False,
    ) -> None:
        self.provider = provider
        self.model_name = model
        self.supports_vision = supports_vision
        self._reply = reply
        self._chat_error = chat_error
        self._stream_script = stream_script or ["回答"]
        self.chat_calls: list[str] = []
        self.stream_calls: list[str] = []

    async def chat(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> LLMReply:
        self.chat_calls.append(message)
        if self._chat_error is not None:
            raise self._chat_error
        return LLMReply(reply=self._reply, provider=self.provider, model=self.model_name)

    async def astream(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> AsyncIterator[LLMStreamDelta]:
        self.stream_calls.append(message)
        for item in self._stream_script:
            if isinstance(item, str):
                yield LLMStreamDelta(text=item)
            elif isinstance(item, Exception):
                raise item
        yield LLMStreamDelta(finish_reason="stop")

    async def aclose(self) -> None:
        return None


LOCAL_ERROR = LLMTimeoutError("本地超时")
CLOUD_ERROR = LLMError("云端也炸了")


def make_router(**overrides: bool) -> ModelRouter:
    kwargs: dict[str, bool] = {"cloud_ready": True, "cloud_vision": False, "local_enabled": True}
    kwargs.update(overrides)
    return ModelRouter(**kwargs)


def make_routing(
    *,
    local: FakeEngine | None,
    cloud: FakeEngine | None,
    router: ModelRouter | None = None,
    daily_call_limit: int = 0,
) -> RoutingLLMClient:
    return RoutingLLMClient(
        local=local,
        cloud=cloud,
        router=router or make_router(),
        daily_call_limit=daily_call_limit,
    )


async def run_chat(client: RoutingLLMClient, message: str = "你好") -> LLMReply:
    return await client.chat(message)


def run_stream(client: RoutingLLMClient, message: str = "你好") -> tuple[str, bool]:
    async def run() -> tuple[str, bool]:
        parts: list[str] = []
        try:
            async for delta in client.astream(message):
                if delta.text:
                    parts.append(delta.text)
            return "".join(parts), True
        except LLMError:
            return "".join(parts), False

    return asyncio.run(run())


# ---------------------------------------------------------------- 构造


def test_cannot_construct_without_any_engine() -> None:
    with pytest.raises(ValueError):
        make_routing(local=None, cloud=None)


# ---------------------------------------------------------------- 一次性调用


def test_local_success_never_touches_the_cloud() -> None:
    local = FakeEngine(provider="local", model="qwen", reply="本地回答")
    cloud = FakeEngine(provider="cloud", model="deepseek")
    client = make_routing(local=local, cloud=cloud)

    reply = asyncio.run(run_chat(client))

    assert reply.reply == "本地回答"
    assert reply.provider == "local"
    assert cloud.chat_calls == []
    assert client.last_fallback_event is None  # 没发生兜底
    assert client.provider == "local"


def test_local_failure_falls_back_to_cloud() -> None:
    local = FakeEngine(provider="local", model="qwen", chat_error=LOCAL_ERROR)
    cloud = FakeEngine(provider="cloud", model="deepseek", reply="云端回答")
    client = make_routing(local=local, cloud=cloud)

    reply = asyncio.run(run_chat(client))

    assert reply.reply == "云端回答"
    assert reply.provider == "cloud"
    assert client.provider == "cloud"  # 动态属性如实反映"这条是谁答的"
    assert local.chat_calls == ["你好"]
    assert cloud.chat_calls == ["你好"]
    event = client.last_fallback_event
    assert event is not None
    assert event.local_failed is True
    assert event.provider == "cloud"
    assert event.model == "deepseek"


def test_fallback_event_carries_the_request_context() -> None:
    """spec 要求兜底记录 session_id——由路由层经 contextvar 传入。"""
    local = FakeEngine(provider="local", model="qwen", chat_error=LOCAL_ERROR)
    cloud = FakeEngine(provider="cloud", model="deepseek")
    client = make_routing(local=local, cloud=cloud)

    async def run() -> None:
        token = set_fallback_context(session_id="ses-123", request_id="req-abc")
        try:
            await client.chat("你好")
        finally:
            reset_fallback_context(token)

    asyncio.run(run())

    event = client.last_fallback_event
    assert event is not None
    assert event.session_id == "ses-123"
    assert event.request_id == "req-abc"
    payload = event.to_dict()
    for key in ("timestamp", "session_id", "reason_code", "local_failed", "provider", "model"):
        assert key in payload


def test_both_engines_failing_raises_a_clear_error() -> None:
    """两端都失败 → `llm_fallback_exhausted`，details 带两边的错误码。"""
    local = FakeEngine(provider="local", model="qwen", chat_error=LOCAL_ERROR)
    cloud = FakeEngine(provider="cloud", model="deepseek", chat_error=CLOUD_ERROR)
    client = make_routing(local=local, cloud=cloud)

    with pytest.raises(LLMFallbackExhaustedError) as excinfo:
        asyncio.run(run_chat(client))

    assert excinfo.value.code == "llm_fallback_exhausted"
    assert excinfo.value.details["local_error"] == LOCAL_ERROR.code
    assert excinfo.value.details["cloud_error"] == CLOUD_ERROR.code


def test_router_saying_local_means_cloud_is_never_called() -> None:
    """路由器判 LOCAL（例如云端没开）：本地失败如实上抛，云端一次都不被调。"""
    local = FakeEngine(provider="local", model="qwen", chat_error=LOCAL_ERROR)
    cloud = FakeEngine(provider="cloud", model="deepseek")
    client = make_routing(
        local=local,
        cloud=cloud,
        router=make_router(cloud_ready=False),
    )

    with pytest.raises(LLMTimeoutError):
        asyncio.run(run_chat(client))

    assert cloud.chat_calls == []


def test_vision_task_without_cloud_vision_never_reaches_the_cloud() -> None:
    """spec 硬要求：云端不支持视觉时，带图任务失败就失败，不发图过去。"""
    local = FakeEngine(provider="local", model="qwen", supports_vision=True,
                       chat_error=LOCAL_ERROR)
    cloud = FakeEngine(provider="cloud", model="deepseek")
    client = make_routing(
        local=local,
        cloud=cloud,
        router=make_router(cloud_vision=False),
    )
    options = LLMChatOptions(
        images=(LLMImage(mime_type="image/png", data_base64="QUJD"),)
    )

    with pytest.raises(LLMTimeoutError):
        asyncio.run(client.chat("识别", options=options))

    assert cloud.chat_calls == []


def test_vision_task_falls_back_when_cloud_has_vision() -> None:
    local = FakeEngine(provider="local", model="qwen", supports_vision=True,
                       chat_error=LOCAL_ERROR)
    cloud = FakeEngine(provider="cloud", model="qwen-vl", reply="云端识别结果",
                       supports_vision=True)
    client = make_routing(
        local=local,
        cloud=cloud,
        router=make_router(cloud_vision=True),
    )
    options = LLMChatOptions(
        images=(LLMImage(mime_type="image/png", data_base64="QUJD"),)
    )

    reply = asyncio.run(client.chat("识别", options=options))

    assert reply.provider == "cloud"
    assert cloud.chat_calls == ["识别"]


def test_local_disabled_routes_straight_to_cloud() -> None:
    """验收项"关闭本地模型后自动使用 cloud"：本地引擎为 None。"""
    cloud = FakeEngine(provider="cloud", model="deepseek", reply="云端回答")
    client = make_routing(
        local=None,
        cloud=cloud,
        router=make_router(local_enabled=False),
    )

    reply = asyncio.run(run_chat(client))

    assert reply.provider == "cloud"
    assert reply.reply == "云端回答"


# ---------------------------------------------------------------- 循环保护


def test_fallback_happens_at_most_once_per_request() -> None:
    """循环保护：本地 → 云端是单向链，云端失败**不会**再回本地，
    也不存在第二次云端尝试——一次请求最多一次兜底。"""
    local = FakeEngine(provider="local", model="qwen", chat_error=LOCAL_ERROR)
    cloud = FakeEngine(provider="cloud", model="deepseek", chat_error=CLOUD_ERROR)
    client = make_routing(local=local, cloud=cloud)

    with pytest.raises(LLMFallbackExhaustedError):
        asyncio.run(run_chat(client))

    assert local.chat_calls == ["你好"]  # 只调了一次
    assert cloud.chat_calls == ["你好"]  # 也只调了一次


# ---------------------------------------------------------------- 每日上限


def test_daily_limit_blocks_the_fallback_and_reports_both_facts() -> None:
    """上限用完：本地失败后不再兜底。错误要说清**两件事**——
    本地失败了、云端配额也没了（只报"本地超时"会让人以为还能重试）。"""
    local = FakeEngine(provider="local", model="qwen", chat_error=LOCAL_ERROR)
    cloud = FakeEngine(provider="cloud", model="deepseek")
    client = make_routing(local=local, cloud=cloud, daily_call_limit=1)

    asyncio.run(run_chat(client))  # 第一次：本地失败 → 云端成功（用掉配额）

    with pytest.raises(LLMDailyLimitError) as excinfo:
        asyncio.run(run_chat(client))  # 第二次：配额没了，云端一次都不被调

    assert excinfo.value.details["local_error"] == LOCAL_ERROR.code
    assert excinfo.value.details["daily_limit"] == 1
    assert cloud.chat_calls == ["你好"]


def test_daily_limit_raises_a_clear_error_when_cloud_is_the_only_engine() -> None:
    """本地被关闭 + 配额耗尽 → 明确的 429 `llm_daily_limit_reached`。"""
    cloud = FakeEngine(provider="cloud", model="deepseek")
    client = make_routing(
        local=None,
        cloud=cloud,
        router=make_router(local_enabled=False),
        daily_call_limit=1,
    )

    asyncio.run(run_chat(client))  # 用掉唯一配额

    with pytest.raises(LLMDailyLimitError) as excinfo:
        asyncio.run(run_chat(client))

    assert excinfo.value.code == "llm_daily_limit_reached"
    assert excinfo.value.status_code == 429
    assert cloud.chat_calls == ["你好"]  # 超限后不再调用


def test_zero_limit_means_unlimited() -> None:
    cloud = FakeEngine(provider="cloud", model="deepseek")
    client = make_routing(
        local=None,
        cloud=cloud,
        router=make_router(local_enabled=False),
        daily_call_limit=0,
    )

    for _ in range(3):
        reply = asyncio.run(run_chat(client))
        assert reply.provider == "cloud"


# ---------------------------------------------------------------- 流式兜底


def test_stream_local_failure_before_first_delta_falls_back() -> None:
    """本地流在**第一个增量之前**失败 → 换云端，学生看到完整回答。"""
    local = FakeEngine(
        provider="local", model="qwen",
        stream_script=[LLMTimeoutError("本地超时")],
    )
    cloud = FakeEngine(provider="cloud", model="deepseek", stream_script=["云端", "回答"])
    client = make_routing(local=local, cloud=cloud)

    text, finished = run_stream(client)

    assert text == "云端回答"
    assert finished is True
    assert client.provider == "cloud"
    assert client.last_fallback_event is not None
    assert client.last_fallback_event.streamed is True


def test_stream_local_failure_after_deltas_propagates() -> None:
    """本地已经吐过正文再失败：**不能**换云端重讲一遍，如实上抛。"""
    local = FakeEngine(
        provider="local", model="qwen",
        stream_script=["半截", LLMTimeoutError("中途炸了")],
    )
    cloud = FakeEngine(provider="cloud", model="deepseek")
    client = make_routing(local=local, cloud=cloud)

    text, finished = run_stream(client)

    assert text == "半截"  # 已输出的部分保留
    assert finished is False
    assert cloud.stream_calls == []


def test_stream_local_success_never_touches_the_cloud() -> None:
    local = FakeEngine(provider="local", model="qwen", stream_script=["本", "地"])
    cloud = FakeEngine(provider="cloud", model="deepseek")
    client = make_routing(local=local, cloud=cloud)

    text, finished = run_stream(client)

    assert text == "本地"
    assert finished is True
    assert cloud.stream_calls == []
    assert client.last_fallback_event is None


def test_stream_daily_limit_blocks_the_cloud_fallback() -> None:
    local = FakeEngine(provider="local", model="qwen",
                       stream_script=[LLMTimeoutError("本地超时")])
    cloud = FakeEngine(provider="cloud", model="deepseek", stream_script=["云端"])
    client = make_routing(local=local, cloud=cloud, daily_call_limit=1)

    run_stream(client)  # 第一次：兜底成功，用掉配额

    text, finished = run_stream(client)  # 第二次：配额没了

    assert finished is False
    assert cloud.stream_calls == ["你好"]


# ---------------------------------------------------------------- 上下文


def test_fallback_context_defaults_to_empty() -> None:
    assert current_fallback_context() == {}


def test_fallback_context_can_be_set_and_reset() -> None:
    token = set_fallback_context(session_id="ses-1", request_id="req-1")
    try:
        assert current_fallback_context() == {"session_id": "ses-1", "request_id": "req-1"}
    finally:
        reset_fallback_context(token)

    assert current_fallback_context() == {}
