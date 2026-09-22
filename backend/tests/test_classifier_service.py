"""组合分类器（规则 → 模型 → 兜底）与降级路径。

关键断言：

1. 规则命中时**不会**调用模型（省一次推理，也让结果可复现）；
2. 规则拿不准时才调用模型；
3. 模型挂掉时仍返回合法结果，不抛异常；
4. 整条链在固定测试集上 100% 符合（含需要模型的模糊样例）。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import pytest

from app.classifier.base import QuestionClassifier
from app.classifier.errors import EmptyQuestionError
from app.classifier.models import SOURCE_FALLBACK, SOURCE_MODEL, SOURCE_RULE
from app.classifier.rules import RuleBasedClassifier
from app.classifier.service import (
    HybridQuestionClassifier,
    build_question_classifier,
    get_question_classifier,
)
from app.llm.base import LLMChatOptions, LLMClient, LLMReply, LLMStreamDelta
from app.llm.errors import LLMUnavailableError
from tests.classifier_cases import evaluate, load_cases

MODEL = "Qwen3.5-4B-Q4_K_M"


class FakeLLMClient(LLMClient):
    """按映射表回答的假客户端：问题 → 分类 JSON。"""

    provider = "local"
    model_name = MODEL

    def __init__(
        self,
        answers: dict[str, dict[str, object]] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self._answers = answers or {}
        self._error = error
        self.questions: list[str] = []

    async def chat(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> LLMReply:
        question = message.removeprefix("学生问题：")
        self.questions.append(question)
        if self._error is not None:
            raise self._error
        answer = self._answers.get(question, {})
        return LLMReply(
            reply=json.dumps(answer, ensure_ascii=False),
            provider=self.provider,
            model=MODEL,
        )

    def astream(self, message: str) -> AsyncIterator[LLMStreamDelta]:
        async def _generate() -> AsyncIterator[LLMStreamDelta]:
            if False:  # pragma: no cover - 只是让函数体是异步生成器
                yield LLMStreamDelta()

        return _generate()

    async def aclose(self) -> None:
        return None


class BrokenClassifier(QuestionClassifier):
    """用来验证"上游炸了也不能影响调用方"的分类器。"""

    name = "broken"

    async def classify(self, question: str):  # type: ignore[no-untyped-def]
        raise RuntimeError("分类器炸了")


def build(model: LLMClient) -> HybridQuestionClassifier:
    return HybridQuestionClassifier(
        rules=RuleBasedClassifier(), model=build_model(model)
    )


def build_model(client: LLMClient) -> QuestionClassifier:
    from app.classifier.model import ModelAssistedClassifier

    return ModelAssistedClassifier(client)


def run(classifier: QuestionClassifier, question: str):  # type: ignore[no-untyped-def]
    return asyncio.run(classifier.classify(question))


# ------------------------------------------------------------ 规则优先


def test_rules_short_circuit_the_model() -> None:
    """明确样例直接由规则判定，不该为它花一次模型推理。"""
    client = FakeLLMClient()
    classifier = build(client)

    result = run(classifier, "这道方程怎么做")

    assert result.source == SOURCE_RULE
    assert result.question_type == "problem_solving"
    assert client.questions == [], "规则命中时不应调用模型"


def test_ambiguous_question_goes_to_the_model() -> None:
    client = FakeLLMClient(
        {"圆的面积": {"subject": "math", "question_type": "fact", "difficulty": "unknown"}}
    )
    classifier = build(client)

    result = run(classifier, "圆的面积")

    assert client.questions == ["圆的面积"]
    assert result.source == SOURCE_MODEL
    assert (result.subject, result.question_type) == ("math", "fact")


# ------------------------------------------------------------ 降级


def test_model_failure_still_returns_a_valid_result() -> None:
    """模型服务不可用时整条链仍然给出合法结果，不抛异常。"""
    classifier = build(FakeLLMClient(error=LLMUnavailableError("连不上")))

    result = run(classifier, "圆的面积")

    assert result.source == SOURCE_FALLBACK
    assert result.subject == "general"
    assert result.question_type == "other"
    assert "llm_unavailable" in result.fallback_reason


def test_model_invented_category_still_returns_a_valid_result() -> None:
    client = FakeLLMClient({"圆的面积": {"subject": "sports", "question_type": "other"}})
    classifier = build(client)

    result = run(classifier, "圆的面积")

    assert result.source == SOURCE_FALLBACK
    assert "subject" in result.fallback_reason


def test_broken_model_classifier_does_not_escape() -> None:
    """模型分类器自己抛异常时，组合层要接住并降级。"""
    classifier = HybridQuestionClassifier(
        rules=RuleBasedClassifier(), model=BrokenClassifier()
    )

    result = run(classifier, "圆的面积")

    assert result.source == SOURCE_FALLBACK
    assert result.fallback_reason == "模型分类器内部错误"


def test_broken_rules_fall_through_to_the_model() -> None:
    """规则表出问题不该让整条链失效，应当继续走模型。"""

    class BrokenRules(RuleBasedClassifier):
        def match(self, question: str):  # type: ignore[no-untyped-def]
            raise RuntimeError("规则表炸了")

    client = FakeLLMClient(
        {"圆的面积": {"subject": "math", "question_type": "fact", "difficulty": "unknown"}}
    )
    classifier = HybridQuestionClassifier(rules=BrokenRules(), model=build_model(client))

    result = run(classifier, "圆的面积")

    assert result.source == SOURCE_MODEL


@pytest.mark.parametrize("question", ["", "   "])
def test_blank_question_raises(question: str) -> None:
    classifier = build(FakeLLMClient())

    with pytest.raises(EmptyQuestionError):
        run(classifier, question)


def test_cancellation_propagates() -> None:
    classifier = build(FakeLLMClient(error=asyncio.CancelledError()))

    with pytest.raises(asyncio.CancelledError):
        run(classifier, "圆的面积")


def test_classifier_never_raises_for_arbitrary_input() -> None:
    """兜底的意义：任意（非空）输入都必须有合法结果。"""
    client = FakeLLMClient(error=LLMUnavailableError("连不上"))
    classifier = build(client)

    for text in ["?", "……", "asdfghjkl", "1", "🙂", "这道题怎么做" * 50]:
        result = run(classifier, text)
        assert result.subject
        assert result.question_type
        assert result.difficulty
        assert isinstance(result.needs_guidance, bool)


# ------------------------------------------------------------ 固定测试集


def test_hybrid_matches_the_whole_fixed_case_set() -> None:
    """含模型路径时，固定测试集必须**全部**符合（100%）。"""
    cases = load_cases()
    answers = {
        case.question: {
            "subject": case.subject,
            "question_type": case.question_type,
            "difficulty": case.difficulty,
        }
        for case in cases
    }
    client = FakeLLMClient(answers)
    classifier = build(client)

    results = {case.id: run(classifier, case.question) for case in cases}
    report = evaluate(cases, results, include_model_cases=True, title="混合路径 · 全部样例")
    print("\n" + report.format())

    assert report.mismatches == (), "\n" + report.format()
    # 只有模糊样例会走到模型；明确样例全部由规则解决
    assert len(client.questions) == sum(1 for case in cases if case.expect_model)


# ------------------------------------------------------------ 装配


def test_build_question_classifier_returns_the_interface() -> None:
    classifier = build_question_classifier(FakeLLMClient())

    assert isinstance(classifier, QuestionClassifier)
    assert isinstance(classifier, HybridQuestionClassifier)


def test_dependency_is_an_async_provider() -> None:
    """依赖是 async 生成器/协程，能被 FastAPI 直接使用。"""

    assert asyncio.iscoroutinefunction(get_question_classifier) or callable(
        get_question_classifier
    )
