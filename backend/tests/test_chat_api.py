"""`POST /api/chat` 接口自动测试。

用假客户端替换依赖，不依赖真实模型、真实网络或真实 API Key。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fastapi.testclient import TestClient

from app.llm.base import LLMClient, LLMReply, LLMStreamDelta
from app.llm.errors import LLMTimeoutError, LLMUnavailableError
from app.llm.provider import get_llm_client

MODEL = "Qwen3.5-4B-Q4_K_M"


class FakeLLMClient(LLMClient):
    """记录调用情况的假客户端。"""

    provider = "local"
    model_name = MODEL

    def __init__(self, *, reply: str = "1 + 1 = 2", error: Exception | None = None) -> None:
        self._reply = reply
        self._error = error
        self.received: list[str] = []
        self.closed = False

    async def chat(self, message: str) -> LLMReply:
        self.received.append(message)
        if self._error is not None:
            raise self._error
        return LLMReply(reply=self._reply, provider=self.provider, model=MODEL)

    def astream(self, message: str) -> AsyncIterator[LLMStreamDelta]:
        async def _generate() -> AsyncIterator[LLMStreamDelta]:
            self.received.append(message)
            if self._error is not None:
                raise self._error
            yield LLMStreamDelta(text=self._reply)
            yield LLMStreamDelta(finish_reason="stop")

        return _generate()

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture()
def install_fake_client(client: TestClient):
    """把 `get_llm_client` 依赖换成假实现，并在用例结束后恢复。"""

    def _install(fake: FakeLLMClient) -> FakeLLMClient:
        async def _override():
            try:
                yield fake
            finally:
                await fake.aclose()

        client.app.dependency_overrides[get_llm_client] = _override
        return fake

    yield _install
    client.app.dependency_overrides.clear()


# ---------------------------------------------------------------- 正常路径


def test_chat_returns_reply_provider_and_model(
    client: TestClient, install_fake_client
) -> None:
    fake = install_fake_client(FakeLLMClient(reply="1 + 1 = 2"))

    response = client.post("/api/chat", json={"message": "1+1=?"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["reply"] == "1 + 1 = 2"
    assert payload["provider"] == "local"
    assert payload["model"] == MODEL
    assert fake.received == ["1+1=?"]


def test_chat_response_exposes_exactly_three_fields(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(FakeLLMClient())

    payload = client.post("/api/chat", json={"message": "hi"}).json()

    assert set(payload.keys()) == {"reply", "provider", "model"}
    assert "reasoning_content" not in payload


def test_message_is_trimmed_before_reaching_the_model(
    client: TestClient, install_fake_client
) -> None:
    fake = install_fake_client(FakeLLMClient())

    client.post("/api/chat", json={"message": "  你好  "})

    assert fake.received == ["你好"]


def test_response_carries_request_id(client: TestClient, install_fake_client) -> None:
    install_fake_client(FakeLLMClient())

    response = client.post("/api/chat", json={"message": "hi"})

    assert response.headers["X-Request-ID"]


def test_client_is_closed_after_request(client: TestClient, install_fake_client) -> None:
    fake = install_fake_client(FakeLLMClient())

    client.post("/api/chat", json={"message": "hi"})

    assert fake.closed is True


# ---------------------------------------------------------------- 入参校验


@pytest.mark.parametrize("payload", [{}, {"message": ""}, {"message": "   "}])
def test_invalid_message_is_rejected(
    client: TestClient, install_fake_client, payload: dict
) -> None:
    fake = install_fake_client(FakeLLMClient())

    response = client.post("/api/chat", json=payload)

    assert response.status_code == 422
    body = response.json()
    assert set(body.keys()) == {"error"}
    assert body["error"]["code"] == "validation_error"
    assert body["error"]["request_id"]
    assert fake.received == []


def test_too_long_message_is_rejected(client: TestClient, install_fake_client) -> None:
    install_fake_client(FakeLLMClient())

    response = client.post("/api/chat", json={"message": "很" * 4001})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


# ---------------------------------------------------------------- 错误路径


def test_unavailable_model_service_is_structured_error(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(
        FakeLLMClient(
            error=LLMUnavailableError(
                "无法连接本地模型服务，请确认 llama-server 已启动",
                details={"endpoint": "http://127.0.0.1:8080/v1/chat/completions"},
            )
        )
    )

    response = client.post("/api/chat", json={"message": "hi"})

    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "llm_unavailable"
    assert "llama-server" in body["error"]["message"]
    assert body["error"]["details"]["endpoint"].endswith("/chat/completions")
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]


def test_model_timeout_is_structured_error(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(
        FakeLLMClient(error=LLMTimeoutError("本地模型服务在 120 秒内没有响应"))
    )

    response = client.post("/api/chat", json={"message": "hi"})

    assert response.status_code == 504
    assert response.json()["error"]["code"] == "llm_timeout"


def test_method_not_allowed_on_api_chat(client: TestClient) -> None:
    response = client.get("/api/chat")

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"
