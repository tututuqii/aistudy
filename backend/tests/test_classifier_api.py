"""`POST /api/classify` 接口测试。

除了接口本身的契约，这里还守着 V0.5 最重要的一条边界：
**分类结果不得改变回答策略**——所以有两条用例专门检查聊天路由根本没有引用分类器。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import chat as chat_module
from app.api import classify as classify_module
from app.api.classify import MAX_QUESTION_CHARS
from app.classifier.base import QuestionClassifier
from app.classifier.models import QuestionClassification
from app.classifier.service import get_question_classifier
from app.llm.base import LLMChatOptions, LLMClient, LLMReply, LLMStreamDelta
from app.llm.errors import LLMUnavailableError
from app.llm.provider import get_llm_client

MODEL = "Qwen3.5-4B-Q4_K_M"
CLASSIFY_PATH = "/api/classify"

BACKEND_ROOT = Path(__file__).resolve().parents[1]


class FakeLLMClient(LLMClient):
    """分类接口用：返回固定 JSON；`/api/chat` 用：返回一句话。"""

    provider = "local"
    model_name = MODEL

    def __init__(self, *, reply: str = "模型返回的分类 JSON", error: Exception | None = None) -> None:
        self._reply = reply
        self._error = error
        self.questions: list[str] = []

    async def chat(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> LLMReply:
        self.questions.append(message)
        if self._error is not None:
            raise self._error
        return LLMReply(reply=self._reply, provider=self.provider, model=MODEL)

    def astream(self, message: str) -> AsyncIterator[LLMStreamDelta]:
        async def _generate() -> AsyncIterator[LLMStreamDelta]:
            yield LLMStreamDelta(text="好的")
            yield LLMStreamDelta(finish_reason="stop")

        return _generate()

    async def aclose(self) -> None:
        return None


class BrokenClassifier(QuestionClassifier):
    name = "broken"

    async def classify(self, question: str) -> QuestionClassification:
        raise RuntimeError("分类器炸了")


@pytest.fixture()
def install_fake_client(client: TestClient):
    """替换 `get_llm_client`（分类与聊天共用同一个依赖）。"""

    def _install(fake: FakeLLMClient) -> FakeLLMClient:
        async def _override() -> AsyncIterator[LLMClient]:
            try:
                yield fake
            finally:
                await fake.aclose()

        client.app.dependency_overrides[get_llm_client] = _override
        return fake

    yield _install
    client.app.dependency_overrides.clear()


# ------------------------------------------------------------ 契约


@pytest.mark.parametrize(
    ("question", "subject", "question_type"),
    [
        ("apple 是什么意思", "english", "translation"),
        ("长方形面积公式是什么", "math", "fact"),
        ("这道方程怎么做", "math", "problem_solving"),
        ("帮我修改这篇作文", "chinese", "writing_review"),
        ("给我出五道分数题", "math", "practice"),
    ],
)
def test_acceptance_samples_over_http(
    client: TestClient, question: str, subject: str, question_type: str
) -> None:
    response = client.post(CLASSIFY_PATH, json={"message": question})

    assert response.status_code == 200
    payload = response.json()
    assert payload["subject"] == subject
    assert payload["question_type"] == question_type
    assert payload["needs_guidance"] is (question_type in {"problem_solving", "homework", "mistake_analysis", "writing_review"})
    # 五条验收样例都是明确样例，应当由规则直接命中，不花模型推理
    assert payload["source"] == "rule"


def test_response_carries_the_whole_contract(client: TestClient) -> None:
    payload = client.post(CLASSIFY_PATH, json={"message": "apple 是什么意思"}).json()

    for key in (
        "subject",
        "subject_label",
        "question_type",
        "question_type_label",
        "difficulty",
        "difficulty_label",
        "needs_guidance",
        "source",
        "confidence",
        "matched",
        "fallback_reason",
        "notes",
    ):
        assert key in payload, key
    assert payload["subject_label"] == "英语"
    assert payload["question_type_label"] == "翻译释义"


def test_rule_unsure_question_is_handed_to_the_model(
    client: TestClient, install_fake_client
) -> None:
    """规则拿不准时交给模型；模型给的东西也不合法时降级成兜底结果。"""
    fake = install_fake_client(FakeLLMClient(reply="这个问题的科目是数学。"))

    payload = client.post(CLASSIFY_PATH, json={"message": "嗯"}).json()

    assert fake.questions == ["学生问题：嗯"]
    assert payload["source"] == "fallback"
    assert (payload["subject"], payload["question_type"]) == ("general", "other")
    assert payload["fallback_reason"]


def test_rule_hit_never_calls_the_model(
    client: TestClient, install_fake_client
) -> None:
    """明确样例由规则解决，不该白白花一次推理。"""
    fake = install_fake_client(FakeLLMClient())

    payload = client.post(CLASSIFY_PATH, json={"message": "这道方程怎么做"}).json()

    assert payload["source"] == "rule"
    assert fake.questions == []


def test_model_path_is_used_when_rules_are_unsure(
    client: TestClient, install_fake_client
) -> None:
    fake = install_fake_client(
        FakeLLMClient(
            reply=json.dumps(
                {"subject": "math", "question_type": "fact", "difficulty": "unknown"},
                ensure_ascii=False,
            )
        )
    )

    payload = client.post(CLASSIFY_PATH, json={"message": "圆的面积"}).json()

    assert payload["source"] == "model"
    assert (payload["subject"], payload["question_type"]) == ("math", "fact")
    assert fake.questions == ["学生问题：圆的面积"]


def test_model_outage_does_not_break_the_endpoint(
    client: TestClient, install_fake_client
) -> None:
    """模型不可用时接口仍返回 200 + 兜底结果，而不是 5xx。"""
    install_fake_client(FakeLLMClient(error=LLMUnavailableError("连不上")))

    response = client.post(CLASSIFY_PATH, json={"message": "圆的面积"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["source"] == "fallback"
    assert "llm_unavailable" in payload["fallback_reason"]


def test_invented_category_from_model_is_rejected(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(
        FakeLLMClient(reply=json.dumps({"subject": "sports", "question_type": "other"}))
    )

    payload = client.post(CLASSIFY_PATH, json={"message": "圆的面积"}).json()

    assert payload["source"] == "fallback"
    assert payload["subject"] == "general"


# ------------------------------------------------------------ 入参校验


@pytest.mark.parametrize("message", ["", "   ", "\n"])
def test_blank_message_is_rejected(client: TestClient, message: str) -> None:
    response = client.post(CLASSIFY_PATH, json={"message": message})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_missing_message_is_rejected(client: TestClient) -> None:
    response = client.post(CLASSIFY_PATH, json={})

    assert response.status_code == 422


def test_overlong_message_is_rejected(client: TestClient) -> None:
    response = client.post(CLASSIFY_PATH, json={"message": "题" * (MAX_QUESTION_CHARS + 1)})

    assert response.status_code == 422


def test_length_limit_matches_the_chat_endpoint() -> None:
    """同一个问题不能在两个接口上一个能收发、另一个 422。"""
    assert MAX_QUESTION_CHARS == chat_module.MAX_MESSAGE_CHARS


def test_wrong_method_is_405(client: TestClient) -> None:
    assert client.get(CLASSIFY_PATH).status_code == 405


def test_validation_error_carries_request_id(client: TestClient) -> None:
    response = client.post(CLASSIFY_PATH, json={"message": ""})

    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


# ------------------------------------------------------------ 与聊天解耦


def test_chat_route_does_not_reference_the_classifier() -> None:
    """V0.5 明确禁止：分类结果不得改变回答策略。

    直接检查源码，比任何运行时断言都更难绕过。
    """
    source = (BACKEND_ROOT / "app" / "api" / "chat.py").read_text(encoding="utf-8")

    assert "classifier" not in source
    assert "classify" not in source


def test_local_client_does_not_reference_the_classifier() -> None:
    source = (BACKEND_ROOT / "app" / "llm" / "local.py").read_text(encoding="utf-8")

    assert "classifier" not in source


def test_classify_module_is_not_imported_by_chat() -> None:
    """反向确认：只有 `app.main` 与自身会引用分类接口。"""
    source = (BACKEND_ROOT / "app" / "api" / "chat.py").read_text(encoding="utf-8")

    assert "app.classifier" not in source
    assert classify_module.router is not None


def test_chat_still_works_with_a_broken_classifier(
    client: TestClient, install_fake_client
) -> None:
    """分类器整条链炸掉，聊天也必须照常工作。"""
    install_fake_client(FakeLLMClient(reply="1 + 1 = 2"))
    client.app.dependency_overrides[get_question_classifier] = BrokenClassifier

    response = client.post("/api/chat", json={"message": "1+1=?"})

    assert response.status_code == 200
    assert response.json()["reply"] == "1 + 1 = 2"


def test_classifier_is_exposed_at_the_documented_path(client: TestClient) -> None:
    """分类接口挂在 /api 前缀下，与其他接口保持一致。"""
    paths = set(client.app.openapi()["paths"])

    assert CLASSIFY_PATH in paths
    assert "/api/chat" in paths
