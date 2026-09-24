"""回合关系识别（`app/teaching/relation.py`）的行为（V0.6.3）。

V0.6.3 要求"优先用规则识别追问与控制意图，只有规则不能判断时才允许调用
可 Mock 的本地分类器"。这里就按这个顺序验：

1. 规则的确定性（命中 / 不命中 / 优先级 / 不收过宽词）；
2. 模型路径的三层保障（约束解码、只认 JSON 对象、枚举校验）与**降级不抛**；
3. 组合路径只在该调模型时才调——用一个记录调用的假客户端来断言。

全部使用假客户端，不依赖真实模型、真实网络或 API Key。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from app.llm.base import LLMChatOptions, LLMClient, LLMReply, LLMStreamDelta
from app.llm.errors import LLMUnavailableError
from app.teaching import (
    TURN_RELATIONS,
    EmptyTurnMessageError,
    HybridTurnRelationClassifier,
    ModelAssistedTurnRelationClassifier,
    RuleBasedTurnRelationClassifier,
    TurnRelation,
)
from app.teaching.relation import (
    RELATION_SYSTEM_PROMPT,
    build_turn_relation_classifier,
    extract_json_object,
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


class _RecordingClassifier(RuleBasedTurnRelationClassifier):
    """记录被调用次数的规则判定器。"""

    def __init__(self) -> None:
        self.calls = 0

    async def classify(self, message: str) -> TurnRelation | None:
        self.calls += 1
        return await super().classify(message)


def classify_rules(message: str) -> TurnRelation | None:
    return asyncio.run(RuleBasedTurnRelationClassifier().classify(message))


# ------------------------------------------------------------------ 词表


def test_turn_relation_enum_is_exactly_the_three_fixed_values() -> None:
    assert [member.name for member in TURN_RELATIONS] == [
        "FOLLOW_UP",
        "NEW_QUESTION",
        "CONTROL",
    ]
    for member in TURN_RELATIONS:
        assert member.value == member.name


# ------------------------------------------------------------------ 规则：追问


@pytest.mark.parametrize(
    "message",
    [
        "不知道",
        "我不知道啊",
        "不会",
        "还是不会",
        "我不会做",
        "没懂",
        "没听懂",
        "听不懂",
        "看不明白",
        "不明白",
        "然后呢",
        "接下来呢",
        "下一步呢",
        "卡住了",
        "想不到",
        "想不出来",
        "没思路",
        "再讲一遍",
        "详细点",
        "还是不对",
    ],
)
def test_rules_detect_follow_up(message: str) -> None:
    assert classify_rules(message) is TurnRelation.FOLLOW_UP


# ------------------------------------------------------------------ 规则：控制意图


@pytest.mark.parametrize(
    "message",
    [
        "直接告诉我",
        "直接说答案",
        "给我答案",
        "我要答案",
        "别提示了",
        "不要提示",
        "换一题",
        "换个题",
        "下一题",
        "新题",
        "另外一道",
        "结束了",
        "不学了",
        "不问了",
        "算了",
        "不用了",
        "停止",
        "就到这里",
    ],
)
def test_rules_detect_control(message: str) -> None:
    assert classify_rules(message) is TurnRelation.CONTROL


def test_control_wins_over_follow_up() -> None:
    """「这道题我不会，换一道」同时命中两边，学生的意图是换题。"""
    assert classify_rules("这道题我还是不会，换一道") is TurnRelation.CONTROL
    assert classify_rules("别提示了，直接告诉我") is TurnRelation.CONTROL


def test_control_rule_is_declared_before_follow_up_rule() -> None:
    """顺序本身就是契约的一部分——反了就会把"换一道"判成追问。"""
    from app.teaching.relation import TURN_RELATION_RULES

    relations = [relation for _rule_id, relation, _patterns in TURN_RELATION_RULES]
    assert relations == [TurnRelation.CONTROL, TurnRelation.FOLLOW_UP]


# ------------------------------------------------------------------ 规则：不猜


@pytest.mark.parametrize(
    "message",
    [
        "为什么天空是蓝色的",
        "什么是质数",
        "3x + 5 = 20 怎么做",
        "帮我修改这篇作文",
        "苹果的英文是什么",
        "谢谢你",
        "x 等于 3",
    ],
)
def test_rules_return_none_when_not_clearly_a_relation(message: str) -> None:
    """判不出就交给模型——规则**不猜**，也不吞掉新题。"""
    assert classify_rules(message) is None


def test_rules_do_not_rely_on_single_character_keywords() -> None:
    """单字关键词的误判远多于命中（与 V0.5 的分类器同一条纪律）。"""
    from app.teaching.relation import TURN_RELATION_RULES

    single = [
        keyword
        for _rule_id, _relation, patterns in TURN_RELATION_RULES
        for keyword in patterns
        if len(keyword) < 2
    ]
    assert single == []


def test_rules_do_not_call_any_model() -> None:
    """规则实现不持有客户端，也不可能发网络请求。"""
    classifier = RuleBasedTurnRelationClassifier()
    assert not hasattr(classifier, "_client")


@pytest.mark.parametrize("bad", ["", "   ", "\n\t "])
def test_rules_reject_blank_messages(bad: str) -> None:
    with pytest.raises(EmptyTurnMessageError) as excinfo:
        asyncio.run(RuleBasedTurnRelationClassifier().classify(bad))
    assert excinfo.value.code == "empty_turn_message"
    assert excinfo.value.status_code == 422


# ------------------------------------------------------------------ 模型路径


def model_classifier(reply: str = "", error: Exception | None = None):  # type: ignore[no-untyped-def]
    client = _FakeClient(reply=reply, error=error)
    return ModelAssistedTurnRelationClassifier(client), client


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ('{"relation": "FOLLOW_UP"}', TurnRelation.FOLLOW_UP),
        ('{"relation": "CONTROL"}', TurnRelation.CONTROL),
        ('{"relation": "NEW_QUESTION"}', TurnRelation.NEW_QUESTION),
        ('```json\n{"relation": "FOLLOW_UP"}\n```', TurnRelation.FOLLOW_UP),
        ('好的：{"relation": "CONTROL"}', TurnRelation.CONTROL),
    ],
)
def test_model_parses_valid_payloads(reply: str, expected: TurnRelation) -> None:
    classifier, _client = model_classifier(reply)
    assert asyncio.run(classifier.classify("然后呢")) is expected


@pytest.mark.parametrize(
    "reply",
    [
        "",
        "好的，我来判断一下",
        "[1, 2, 3]",
        "{}",
        '{"relation": "BOGUS"}',
        '{"relation": 3}',
        '{"relation": "follow_up"}',
        '{"other": "FOLLOW_UP"}',
    ],
)
def test_model_returns_none_when_payload_is_unusable(reply: str) -> None:
    """三层保障里的后两层：只认 JSON 对象、枚举必须是登记过的取值。"""
    classifier, _client = model_classifier(reply)
    assert asyncio.run(classifier.classify("然后呢")) is None


def test_model_downgrades_instead_of_raising_on_llm_error() -> None:
    classifier, _client = model_classifier(error=LLMUnavailableError("模型没起来"))
    assert asyncio.run(classifier.classify("然后呢")) is None


def test_model_passes_strict_options_and_the_raw_message() -> None:
    classifier, client = model_classifier('{"relation": "FOLLOW_UP"}')
    asyncio.run(classifier.classify("  还是不会  "))
    assert client.messages == ["学生说：还是不会"]
    options = client.options[0]
    assert options is not None
    assert options.request_json is True
    assert options.temperature == 0.0
    assert options.max_tokens == 64
    assert options.system_prompt == RELATION_SYSTEM_PROMPT


def test_model_prompt_lists_every_enum_member() -> None:
    """提示词里的枚举是从词表拼出来的，不是手抄的。"""
    for member in TURN_RELATIONS:
        assert member.name in RELATION_SYSTEM_PROMPT


@pytest.mark.parametrize("bad", ["", "   "])
def test_model_rejects_blank_messages(bad: str) -> None:
    classifier, client = model_classifier('{"relation": "FOLLOW_UP"}')
    with pytest.raises(EmptyTurnMessageError):
        asyncio.run(classifier.classify(bad))
    assert client.messages == [], "空消息不该打到模型上"


def test_cancellation_is_not_swallowed() -> None:
    """取消必须原样上抛，否则 SSE 的停止生成会卡住。"""

    class _CancellingClient(_FakeClient):
        async def chat(  # type: ignore[override]
            self, message: str, *, options: LLMChatOptions | None = None
        ) -> LLMReply:
            raise asyncio.CancelledError

    classifier = ModelAssistedTurnRelationClassifier(_CancellingClient())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(classifier.classify("然后呢"))


# ------------------------------------------------------------------ JSON 抽取


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"relation": "FOLLOW_UP"}', {"relation": "FOLLOW_UP"}),
        ('```json\n{"a": 1}\n```', {"a": 1}),
        ('前缀 {"a": 1} 后缀', {"a": 1}),
        ("没有对象", None),
        ("", None),
        ("[1,2]", None),
        ('{"a": 版本}', None),
    ],
)
def test_extract_json_object(text: str, expected: object) -> None:
    assert extract_json_object(text) == expected


# ------------------------------------------------------------------ 组合路径


def test_hybrid_does_not_call_the_model_when_rules_hit() -> None:
    rules = _RecordingClassifier()
    model, client = model_classifier('{"relation": "NEW_QUESTION"}')
    hybrid = HybridTurnRelationClassifier(rules, model)

    assert asyncio.run(hybrid.classify("还是不会")) is TurnRelation.FOLLOW_UP
    assert rules.calls == 1
    assert client.messages == [], "规则命中时不该动用模型"


def test_hybrid_falls_back_to_the_model_when_rules_miss() -> None:
    rules = _RecordingClassifier()
    model, client = model_classifier('{"relation": "NEW_QUESTION"}')
    hybrid = HybridTurnRelationClassifier(rules, model)

    assert asyncio.run(hybrid.classify("什么是质数")) is TurnRelation.NEW_QUESTION
    assert rules.calls == 1
    assert client.messages == ["学生说：什么是质数"]


def test_hybrid_returns_none_when_both_are_unsure() -> None:
    hybrid = HybridTurnRelationClassifier(
        _RecordingClassifier(), model_classifier("不确定")[0]
    )
    assert asyncio.run(hybrid.classify("随便说点什么")) is None


def test_hybrid_survives_a_broken_rule_table() -> None:
    """规则表出问题不该让整条链失效——记堆栈后继续走模型。"""

    class _BrokenRules(RuleBasedTurnRelationClassifier):
        async def classify(self, message: str) -> TurnRelation | None:
            raise RuntimeError("规则表坏了")

    hybrid = HybridTurnRelationClassifier(
        _BrokenRules(), model_classifier('{"relation": "CONTROL"}')[0]
    )
    assert asyncio.run(hybrid.classify("随便说点什么")) is TurnRelation.CONTROL


def test_hybrid_survives_a_broken_model_path() -> None:
    """模型侧自带降级；兜到这一层说明降级本身坏了，也不能往上抛。"""

    class _BrokenModel(ModelAssistedTurnRelationClassifier):
        async def classify(self, message: str) -> TurnRelation | None:
            raise RuntimeError("模型路径坏了")

    hybrid = HybridTurnRelationClassifier(_RecordingClassifier(), _BrokenModel(_FakeClient()))
    assert asyncio.run(hybrid.classify("随便说点什么")) is None


def test_hybrid_still_rejects_blank_messages() -> None:
    hybrid = HybridTurnRelationClassifier(
        _RecordingClassifier(), ModelAssistedTurnRelationClassifier(_FakeClient())
    )
    with pytest.raises(EmptyTurnMessageError):
        asyncio.run(hybrid.classify("   "))


def test_builder_wires_rules_and_model_together() -> None:
    classifier = build_turn_relation_classifier(_FakeClient('{"relation": "CONTROL"}'))
    assert isinstance(classifier, HybridTurnRelationClassifier)
    assert classifier.name == "hybrid"
    assert asyncio.run(classifier.classify("还是不会")) is TurnRelation.FOLLOW_UP
    assert asyncio.run(classifier.classify("什么是质数")) is TurnRelation.CONTROL


def test_classifier_names_are_stable() -> None:
    assert RuleBasedTurnRelationClassifier.name == "rules"
    assert ModelAssistedTurnRelationClassifier.name == "model"
    assert HybridTurnRelationClassifier.name == "hybrid"
