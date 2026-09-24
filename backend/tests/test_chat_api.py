"""`POST /api/chat` 接口自动测试。

用假客户端替换依赖，不依赖真实模型、真实网络或真实 API Key。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.llm.base import LLMChatOptions, LLMClient, LLMReply, LLMStreamDelta
from app.llm.errors import LLMTimeoutError, LLMUnavailableError
from app.llm.provider import get_llm_client
from app.main import create_app

MODEL = "Qwen3.5-4B-Q4_K_M"


class FakeLLMClient(LLMClient):
    """记录调用情况的假客户端。

    V0.6.6 起聊天链路会先跑教学链路（关系判定 / 分类 / 学生回答评估），
    这些组件与生成共用**同一个**客户端，所以 `chat()` 会先被分类器调用一次
    （返回的不是 JSON → 分类器安全兜底成 general/other），然后才轮到生成回答。
    两次调用都进 `received`，断言时看最后一条即可。
    """

    provider = "local"
    model_name = MODEL

    def __init__(self, *, reply: str = "1 + 1 = 2", error: Exception | None = None) -> None:
        self._reply = reply
        self._error = error
        self.received: list[str] = []
        self.closed = False

    async def chat(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> LLMReply:
        self.received.append(message)
        if self._error is not None:
            raise self._error
        return LLMReply(reply=self._reply, provider=self.provider, model=MODEL)

    def astream(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> AsyncIterator[LLMStreamDelta]:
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
    # 第一条是分类器拿到的原始问题；最后一条是真正发给生成模型的 Prompt，
    # 学生的话原样在里面（V0.6.6 起生成走教学链路，不再是裸消息）。
    assert "1+1=?" in fake.received[0]
    assert "1+1=?" in fake.received[-1]


def test_chat_response_exposes_exactly_the_contract_fields(
    client: TestClient, install_fake_client
) -> None:
    """响应结构冻结：正文 + 来源 + 护栏元数据（teaching 关闭时省略）。

    结构稳定性守卫的真正目的是「思考内容不得出现在任何字段里」——
    字段清单随版本演进（V0.8 加了 guard），但 `reasoning_content` 永远不许出现。
    """
    install_fake_client(FakeLLMClient())

    payload = client.post("/api/chat", json={"message": "hi"}).json()

    assert set(payload.keys()) == {"reply", "provider", "model", "guard"}
    assert "reasoning_content" not in payload


def test_message_is_trimmed_before_reaching_the_model(
    client: TestClient, install_fake_client
) -> None:
    fake = install_fake_client(FakeLLMClient())

    client.post("/api/chat", json={"message": "  你好  "})

    assert fake.received, "模型至少应该被调用一次"
    for sent in fake.received:
        assert "你好" in sent
        assert "  你好  " not in sent, "首尾空白必须在校验阶段就 trimming 掉"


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


# ---------------------------------------------------------------- 教学调试元数据


def _install_fake(application, fake: FakeLLMClient) -> None:
    async def _override():
        try:
            yield fake
        finally:
            await fake.aclose()

    application.dependency_overrides[get_llm_client] = _override


def test_teaching_debug_metadata_is_returned_when_enabled(
    test_settings: Settings, install_fake_client
) -> None:
    """`TEACHING_DEBUG=true` 时，响应里要能看到这一轮的教学决策。

    人工验收就靠这四项（策略 / 提示等级 / 是否允许最终答案 / 原因码）。
    「3x+5=20 怎么做」会被**规则**判成 problem_solving（"怎么做"在规则表里），
    于是决策是确定的：引导式解题 + L1 只给方向 + 不给最终答案。
    这比"兜底成 GENERAL"更有信息量——它证明教学引擎的决策真的走到了响应里。
    """
    settings = test_settings.model_copy(update={"teaching_debug": True})
    with TestClient(create_app(settings)) as debug_client:
        _install_fake(debug_client.app, FakeLLMClient())

        payload = debug_client.post("/api/chat", json={"message": "3x+5=20 怎么做"}).json()

    assert set(payload) == {"reply", "provider", "model", "teaching", "guard"}
    teaching = payload["teaching"]
    for key in (
        "strategy",
        "hint_level",
        "allow_final_answer",
        "reason_code",
        "relation",
        "is_new_question",
        "strategy_label",
    ):
        assert key in teaching
    assert teaching["relation"] == "NEW_QUESTION"
    assert teaching["is_new_question"] is True
    assert teaching["question_type"] == "problem_solving"
    assert teaching["classification_source"] == "rule"
    assert teaching["strategy"] == "GUIDED_PROBLEM_SOLVING"
    assert teaching["hint_level"] == "L1_DIRECTION"
    assert teaching["allow_final_answer"] is False
    assert teaching["reason_code"] == "question_type:problem_solving"


def test_teaching_debug_metadata_falls_back_to_general_for_unclear_questions(
    test_settings: Settings, install_fake_client
) -> None:
    """规则与模型都判不出来时，决策必须仍是确定的兜底（GENERAL），不能是空值。"""
    settings = test_settings.model_copy(update={"teaching_debug": True})
    with TestClient(create_app(settings)) as debug_client:
        # 假客户端回的不是 JSON → 分类器安全兜底 → other → GENERAL
        _install_fake(debug_client.app, FakeLLMClient())

        payload = debug_client.post("/api/chat", json={"message": "嗯嗯嗯嗯嗯"}).json()

    teaching = payload["teaching"]
    assert teaching["question_type"] == "other"
    assert teaching["classification_source"] == "fallback"
    assert teaching["strategy"] == "GENERAL"
    assert teaching["allow_final_answer"] is True
    # 「没有提示等级」在响应里表现为字段缺席（response_model_exclude_none）
    assert teaching.get("hint_level") is None


def test_teaching_debug_metadata_is_hidden_by_default(
    client: TestClient, install_fake_client
) -> None:
    """学生正式 UI 默认拿不到调试元数据（teaching 字段整个省略）。"""
    install_fake_client(FakeLLMClient())

    payload = client.post("/api/chat", json={"message": "hi"}).json()

    assert "teaching" not in payload
    assert set(payload) == {"reply", "provider", "model", "guard"}
