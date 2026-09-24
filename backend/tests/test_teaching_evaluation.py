"""学生回答评估（`app/teaching/evaluation.py`）的行为（V0.6.4）。

V0.6.4 要求"「不知道、不会、没懂、想不到」等直接判定为 `STUCK`"、
"「告诉我答案、直接给答案」等直接判定为 `REQUEST_ANSWER`"、"需要判断具体步骤
正误时才调用可 Mock 的模型评估器，并强制枚举输出"。这里就按这个顺序验：

1. 规则只收"明确到不需要理解题目"的说法，其余**交给模型**（返回 `None`）；
2. `REQUEST_ANSWER` 优先于 `STUCK`（"我不会，直接告诉我答案"要答案要紧）；
3. 模型路径的枚举强约束与**降级不抛**；
4. 组合路径只在该调模型时才调——用一个记录调用的假客户端来断言。

全部使用假客户端，不依赖真实模型、真实网络或 API Key。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from app.llm.base import LLMChatOptions, LLMClient, LLMReply, LLMStreamDelta
from app.llm.errors import LLMUnavailableError
from app.teaching import (
    EVALUATION_SYSTEM_PROMPT,
    STUDENT_RESPONSE_RULES,
    STUDENT_RESPONSE_STATUSES,
    EmptyStudentResponseError,
    HybridStudentResponseEvaluator,
    ModelAssistedStudentResponseEvaluator,
    RuleBasedStudentResponseEvaluator,
    StudentResponseStatus,
    build_evaluation_prompt,
    build_student_response_evaluator,
)


class _FakeClient(LLMClient):
    """记录调用的假客户端。"""

    provider = "fake"
    model_name = "fake-model"

    def __init__(self, reply: str = "", error: Exception | None = None) -> None:
        self._reply = reply
        self._error = error
        self.messages: list[str] = []
        self.options: list[LLMChatOptions | None] = []

    async def chat(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> LLMReply:
        self.messages.append(message)
        self.options.append(options)
        if self._error is not None:
            raise self._error
        return LLMReply(reply=self._reply, provider=self.provider, model=self.model_name)

    async def astream(self, message: str) -> AsyncIterator[LLMStreamDelta]:
        raise NotImplementedError
        yield LLMStreamDelta()  # pragma: no cover


class _StubEvaluator(RuleBasedStudentResponseEvaluator):
    """可指定返回值或异常的假评估器，并记录调用次数。"""

    def __init__(
        self,
        result: StudentResponseStatus | None = None,
        error: Exception | None = None,
    ) -> None:
        self._result = result
        self._error = error
        self.calls = 0

    async def evaluate(
        self, message: str, *, question: str | None = None
    ) -> StudentResponseStatus | None:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return self._result


def evaluate_rules(
    message: str, *, question: str | None = None
) -> StudentResponseStatus | None:
    return asyncio.run(
        RuleBasedStudentResponseEvaluator().evaluate(message, question=question)
    )


# ------------------------------------------------------------------ 词表


def test_student_response_status_enum_is_exactly_the_seven_fixed_values() -> None:
    assert [member.name for member in STUDENT_RESPONSE_STATUSES] == [
        "CORRECT",
        "PARTIAL",
        "INCORRECT",
        "STUCK",
        "REQUEST_ANSWER",
        "OFF_TOPIC",
        "UNKNOWN",
    ]
    for member in STUDENT_RESPONSE_STATUSES:
        assert member.value == member.name


# ------------------------------------------------------------------ 规则：STUCK


@pytest.mark.parametrize(
    "message",
    [
        "不知道",
        "我不知道啊",
        "不知道怎么做",
        "不会",
        "还是不会",
        "我不会做",
        "不太会",
        "做不来",
        "想不到",
        "想不出来",
        "没思路",
        "没有思路",
        "没懂",
        "没听懂",
        "听不懂",
        "没看明白",
        "没明白",
        "看不懂",
        "不明白",
        "不理解",
        "搞不懂",
        # V0.6.6 人工验收链路里出现的三种说法（必须都由规则直接判定）
        "完全不会",
        "还是没懂，完整讲一次",
    ],
)
def test_rules_detect_stuck(message: str) -> None:
    assert evaluate_rules(message) is StudentResponseStatus.STUCK


# ------------------------------------------------------- 规则：REQUEST_ANSWER


@pytest.mark.parametrize(
    "message",
    [
        "告诉我答案",
        "直接告诉我",
        "直接告诉我答案",
        "直接说吧",
        "直接说答案",
        "直接给答案",
        "直接给个答案",
        "给我答案",
        "把答案给我",
        "我要答案",
        "说答案",
        "报答案",
    ],
)
def test_rules_detect_request_answer(message: str) -> None:
    assert evaluate_rules(message) is StudentResponseStatus.REQUEST_ANSWER


def test_request_answer_rules_come_before_stuck_rules() -> None:
    """两边的词都命中时，学生的意图是要答案。"""
    assert evaluate_rules("这道题我不会，直接告诉我答案") is (
        StudentResponseStatus.REQUEST_ANSWER
    )
    statuses = [status for _rule_id, status, _patterns in STUDENT_RESPONSE_RULES]
    assert statuses.index(StudentResponseStatus.REQUEST_ANSWER) < statuses.index(
        StudentResponseStatus.STUCK
    )


# ------------------------------------------------- 规则：判不了的交给模型


@pytest.mark.parametrize(
    "message",
    [
        "x=5",
        "3x=15",
        "x=3",
        "先把 5 移到右边",
        "今天天气不错",
        "我觉得答案是 7",
    ],
)
def test_rule_layer_does_not_guess_correctness(message: str) -> None:
    """正确 / 部分正确 / 错误 / 跑题都不是关键词能判的——一律交给模型。

    规则表里**不许**出现任何 `CORRECT` / `PARTIAL` / `INCORRECT` / `OFF_TOPIC`
    的规则：那会把"猜"伪装成"判"。
    """
    assert evaluate_rules(message) is None
    declared = {status for _rule_id, status, _patterns in STUDENT_RESPONSE_RULES}
    assert declared == {StudentResponseStatus.STUCK, StudentResponseStatus.REQUEST_ANSWER}


def test_rule_patterns_have_no_single_character_keyword() -> None:
    """单字关键词会误伤一切（"不会"的"会"、"答案"的"案"）。"""
    for _rule_id, _status, patterns in STUDENT_RESPONSE_RULES:
        for pattern in patterns:
            assert len(pattern) >= 2, pattern


@pytest.mark.parametrize("blank", ["", "   ", "\n\t "])
def test_blank_response_is_rejected_not_treated_as_unknown(blank: str) -> None:
    with pytest.raises(EmptyStudentResponseError):
        evaluate_rules(blank)


def test_rule_evaluator_ignores_the_question() -> None:
    """规则只看回答文本；题面是给模型用的。"""
    assert evaluate_rules("不知道", question="3x+5=20，求 x") is (
        StudentResponseStatus.STUCK
    )


# ------------------------------------------------------------------ 模型路径


def run_model(
    reply: str = "", error: Exception | None = None, message: str = "x=5", **kwargs
) -> tuple[StudentResponseStatus | None, _FakeClient]:
    client = _FakeClient(reply=reply, error=error)
    evaluator = ModelAssistedStudentResponseEvaluator(client, **kwargs)
    result = asyncio.run(evaluator.evaluate(message, question="3x+5=20，求 x"))
    return result, client


@pytest.mark.parametrize("member", STUDENT_RESPONSE_STATUSES)
def test_model_accepts_every_declared_enum_value(member: StudentResponseStatus) -> None:
    result, _client = run_model(reply='{"status": "%s"}' % member.name)
    assert result is member


def test_model_request_forces_json_output() -> None:
    _result, client = run_model(reply='{"status": "CORRECT"}')
    options = client.options[0]
    assert options is not None
    assert options.request_json is True
    assert options.system_prompt == EVALUATION_SYSTEM_PROMPT
    assert options.temperature == 0.0


def test_model_prompt_includes_question_and_answer() -> None:
    _result, client = run_model(reply='{"status": "CORRECT"}', message="x=5")
    assert "3x+5=20" in client.messages[0]
    assert "x=5" in client.messages[0]


def test_model_prompt_works_without_a_question() -> None:
    client = _FakeClient(reply='{"status": "STUCK"}')
    evaluator = ModelAssistedStudentResponseEvaluator(client)
    result = asyncio.run(evaluator.evaluate("不知道"))
    assert result is StudentResponseStatus.STUCK
    assert "学生回答：不知道" in client.messages[0]


def test_model_accepts_unknown_as_a_real_answer() -> None:
    """"模型说 UNKNOWN"与"模型没给出结果"是两回事。"""
    result, _client = run_model(reply='{"status": "UNKNOWN"}')
    assert result is StudentResponseStatus.UNKNOWN


def test_model_tolerates_markdown_fences() -> None:
    result, _client = run_model(reply='```json\n{"status": "PARTIAL"}\n```')
    assert result is StudentResponseStatus.PARTIAL


@pytest.mark.parametrize(
    "reply",
    [
        "好的，是 CORRECT",
        "",
        '{"status": "correct"}',
        '{"status": "BOGUS"}',
        '{"status": "算对了"}',
        '{"answer": "CORRECT"}',
        '{"status": 1}',
        "[1, 2, 3]",
        '{"status": null}',
    ],
)
def test_model_downgrades_to_none_instead_of_raising(reply: str) -> None:
    """非 JSON / 枚举外取值 / 缺字段一律降级成 `None`，绝不抛给学生。"""
    result, _client = run_model(reply=reply)
    assert result is None


def test_model_downgrades_when_upstream_is_unavailable() -> None:
    result, _client = run_model(error=LLMUnavailableError("模型没起来"))
    assert result is None


def test_model_propagates_cancellation() -> None:
    """取消必须原样上抛，否则"停止生成"会卡住。"""
    client = _FakeClient(error=asyncio.CancelledError())
    evaluator = ModelAssistedStudentResponseEvaluator(client)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(evaluator.evaluate("x=5"))


@pytest.mark.parametrize("blank", ["", "  "])
def test_model_rejects_blank_before_calling_the_model(blank: str) -> None:
    client = _FakeClient(reply='{"status": "CORRECT"}')
    evaluator = ModelAssistedStudentResponseEvaluator(client)
    with pytest.raises(EmptyStudentResponseError):
        asyncio.run(evaluator.evaluate(blank))
    assert client.messages == []


# ------------------------------------------------------------------ 组合路径


def test_hybrid_does_not_call_the_model_when_rules_hit() -> None:
    rules = _StubEvaluator(result=StudentResponseStatus.STUCK)
    model = _StubEvaluator(result=StudentResponseStatus.CORRECT)
    hybrid = HybridStudentResponseEvaluator(rules, model)
    result = asyncio.run(hybrid.evaluate("不知道"))
    assert result is StudentResponseStatus.STUCK
    assert rules.calls == 1
    assert model.calls == 0


def test_hybrid_calls_the_model_when_rules_miss() -> None:
    rules = _StubEvaluator(result=None)
    model = _StubEvaluator(result=StudentResponseStatus.CORRECT)
    hybrid = HybridStudentResponseEvaluator(rules, model)
    result = asyncio.run(hybrid.evaluate("x=5"))
    assert result is StudentResponseStatus.CORRECT
    assert (rules.calls, model.calls) == (1, 1)


def test_hybrid_survives_a_broken_rule_table() -> None:
    """规则表炸了不该让整条链失效——记堆栈后改走模型。"""
    rules = _StubEvaluator(error=RuntimeError("规则表坏了"))
    model = _StubEvaluator(result=StudentResponseStatus.INCORRECT)
    hybrid = HybridStudentResponseEvaluator(rules, model)
    assert asyncio.run(hybrid.evaluate("x=3")) is StudentResponseStatus.INCORRECT
    assert model.calls == 1


def test_hybrid_returns_none_when_both_layers_fail() -> None:
    rules = _StubEvaluator(error=RuntimeError("规则表坏了"))
    model = _StubEvaluator(error=RuntimeError("模型层也坏了"))
    hybrid = HybridStudentResponseEvaluator(rules, model)
    assert asyncio.run(hybrid.evaluate("x=3")) is None


@pytest.mark.parametrize("blank", ["", "   "])
def test_hybrid_rejects_blank_before_either_layer(blank: str) -> None:
    rules = _StubEvaluator(result=StudentResponseStatus.STUCK)
    model = _StubEvaluator(result=StudentResponseStatus.STUCK)
    hybrid = HybridStudentResponseEvaluator(rules, model)
    with pytest.raises(EmptyStudentResponseError):
        asyncio.run(hybrid.evaluate(blank))
    assert (rules.calls, model.calls) == (0, 0)


def test_hybrid_propagates_cancellation_from_either_layer() -> None:
    rules = _StubEvaluator(result=None)
    model = _StubEvaluator(error=asyncio.CancelledError())
    hybrid = HybridStudentResponseEvaluator(rules, model)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(hybrid.evaluate("x=5"))


# ------------------------------------------------------------------ 装配


def test_build_student_response_evaluator_wires_rules_and_model() -> None:
    evaluator = build_student_response_evaluator(_FakeClient())
    assert isinstance(evaluator, HybridStudentResponseEvaluator)
    assert evaluator.name == "hybrid"
    # 端到端：规则命中时不碰模型
    assert asyncio.run(evaluator.evaluate("不知道")) is StudentResponseStatus.STUCK


def test_build_evaluation_prompt_shapes() -> None:
    assert build_evaluation_prompt("x=5", "3x+5=20") == "题目：3x+5=20\n学生回答：x=5"
    assert build_evaluation_prompt("不知道", None) == "学生回答：不知道"
    assert build_evaluation_prompt("不知道", "   ") == "学生回答：不知道"
