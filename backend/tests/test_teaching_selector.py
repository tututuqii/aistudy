"""确定性策略选择器（`app/teaching/selector.py`）的契约与边界（V0.6.2）。

三组关注点：

1. **固定映射**：12 个问题类型逐条对上 spec 的映射表。测试里另写一份期望表，
   而不是复用被测对象，否则"表改成什么样测试都过"。
2. **默认决策**：spec 钉死的三条（DIRECT / EXPLAIN 允许直接给出内容、
   GUIDED_PROBLEM_SOLVING 是 L1 且禁止最终答案），以及本版本补的 6 条——
   后者沿用项目已有的"需要引导"语义，用一致性测试钉住（见
   `test_defaults_follow_the_projects_guidance_semantics`）。
3. **边界**：不调用模型、不走 HTTP、不引分类器/路由/数据库、没有对外路由；
   `question` 原文本版本不参与判断；非法输入抛错而不是静默造策略。

注：本文件**允许**同时导入分类器与教学引擎——它是测试，不是运行时代码。
两个子系统之间靠测试守卫一致性，而不是靠跨包 import（`base.py` 的约定）。
"""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path

import pytest

import app as app_package
from app.classifier.taxonomy import GUIDANCE_TYPES, QUESTION_TYPES, needs_guidance_for
from app.teaching import (
    QUESTION_TYPE_STRATEGY,
    REASON_UNCLASSIFIED,
    STRATEGIES,
    STRATEGY_DEFAULTS,
    HintLevel,
    StrategyDefault,
    StrategySelector,
    TeachingDecision,
    TeachingEngine,
    TeachingStrategy,
    UnknownQuestionTypeError,
    build_decision,
    is_hint_level_allowed,
    select_decision,
)
from app.teaching import selector as teaching_selector
from app.teaching.errors import TeachingError

APP_ROOT = Path(app_package.__file__).resolve().parent
SELECTOR_SOURCE = Path(teaching_selector.__file__).read_text(encoding="utf-8")

#: spec 的"固定映射"，逐行照抄
EXPECTED_MAPPING: dict[str, TeachingStrategy] = {
    "fact": TeachingStrategy.DIRECT,
    "translation": TeachingStrategy.DIRECT,
    "concept": TeachingStrategy.EXPLAIN,
    "problem_solving": TeachingStrategy.GUIDED_PROBLEM_SOLVING,
    "homework": TeachingStrategy.GUIDED_PROBLEM_SOLVING,
    "writing": TeachingStrategy.WRITING_COACH,
    "writing_review": TeachingStrategy.WRITING_REVIEW,
    "mistake_analysis": TeachingStrategy.MISTAKE_ANALYSIS,
    "review": TeachingStrategy.REVIEW,
    "practice": TeachingStrategy.PRACTICE,
    "chat": TeachingStrategy.GENERAL,
    "other": TeachingStrategy.GENERAL,
}

#: 每条映射的期望初始决策：hint_level 与 allow_final_answer
EXPECTED_DECISION: dict[str, tuple[HintLevel | None, bool]] = {
    "fact": (None, True),
    "translation": (None, True),
    "concept": (None, True),
    "problem_solving": (HintLevel.L1_DIRECTION, False),
    "homework": (HintLevel.L1_DIRECTION, False),
    "writing": (None, True),
    "writing_review": (HintLevel.L1_DIRECTION, False),
    "mistake_analysis": (HintLevel.L1_DIRECTION, False),
    "review": (None, True),
    "practice": (None, True),
    "chat": (None, True),
    "other": (None, True),
}

L1 = HintLevel.L1_DIRECTION
ALL_TYPES = sorted(EXPECTED_MAPPING)


# ------------------------------------------------------------------ 固定映射


def test_mapping_covers_every_classifier_question_type() -> None:
    """映射表必须覆盖 V0.5 全部 12 个类别，且不多不少（漏项会被下面的逐条测试抓住）。"""
    assert len(QUESTION_TYPES) == 12
    assert set(QUESTION_TYPE_STRATEGY) == set(QUESTION_TYPES)
    assert len(QUESTION_TYPE_STRATEGY) == len(QUESTION_TYPES)


def test_mapping_matches_the_spec_exactly() -> None:
    assert QUESTION_TYPE_STRATEGY == EXPECTED_MAPPING


@pytest.mark.parametrize("question_type", ALL_TYPES)
def test_each_question_type_maps_to_the_expected_strategy(question_type: str) -> None:
    assert QUESTION_TYPE_STRATEGY[question_type] is EXPECTED_MAPPING[question_type]


@pytest.mark.parametrize("question_type", ALL_TYPES)
def test_every_mapping_value_is_a_registered_strategy(question_type: str) -> None:
    """映射的取值只能是枚举成员——不可能"临时写一个字符串策略"。"""
    strategy = QUESTION_TYPE_STRATEGY[question_type]
    assert isinstance(strategy, TeachingStrategy)
    assert strategy in STRATEGIES


def test_mapping_uses_only_the_nine_registered_strategies() -> None:
    assert set(QUESTION_TYPE_STRATEGY.values()) <= set(STRATEGIES)
    assert len(STRATEGIES) == 9


def test_mapping_is_not_mutated_by_selecting() -> None:
    """选择是只读的：调用不会污染那张表。"""
    before = dict(QUESTION_TYPE_STRATEGY)
    for question_type in ALL_TYPES:
        select_decision(question_type)
    assert QUESTION_TYPE_STRATEGY == before


# ------------------------------------------------------------------ 默认决策


def test_defaults_cover_every_strategy() -> None:
    """9 个策略都必须有初始默认决策，否则 `_decide_for` 会 KeyError。"""
    assert set(STRATEGY_DEFAULTS) == set(STRATEGIES)
    assert len(STRATEGY_DEFAULTS) == 9


@pytest.mark.parametrize("strategy", list(STRATEGIES), ids=lambda s: s.name)
def test_every_default_is_a_legal_combination(strategy: TeachingStrategy) -> None:
    """默认决策本身必须过 V0.6.1 的合法性表（不能出现 DIRECT 带 L1 这种组合）。"""
    default = STRATEGY_DEFAULTS[strategy]
    assert isinstance(default, StrategyDefault)
    assert isinstance(default.allow_final_answer, bool)
    assert is_hint_level_allowed(strategy, default.hint_level) is True


def test_spec_pinned_defaults_are_exact() -> None:
    """spec 明确写死的三条。"""
    assert STRATEGY_DEFAULTS[TeachingStrategy.DIRECT] == StrategyDefault(None, True)
    assert STRATEGY_DEFAULTS[TeachingStrategy.EXPLAIN] == StrategyDefault(None, True)
    assert STRATEGY_DEFAULTS[TeachingStrategy.GUIDED_PROBLEM_SOLVING] == StrategyDefault(L1, False)


def test_direct_and_explain_carry_no_hint_level() -> None:
    """DIRECT / EXPLAIN 是"直接给内容"，不该挂提示等级（V0.6.1 的合法性表也是这么定的）。"""
    for strategy in (TeachingStrategy.DIRECT, TeachingStrategy.EXPLAIN):
        assert STRATEGY_DEFAULTS[strategy].hint_level is None
        assert STRATEGY_DEFAULTS[strategy].allow_final_answer is True


@pytest.mark.parametrize("question_type", ALL_TYPES)
def test_defaults_follow_the_projects_guidance_semantics(question_type: str) -> None:
    """本版本补的 6 条不是随手填的：沿用 V0.5 已经确立的"需要引导"语义。

    - 需要引导（把最终答案直接给出去会替学生把思考做完）→ 初始 L1、不给最终答案；
    - 不需要引导 → 不带提示等级、允许直接给出内容。

    这条测试把两个子系统**契约上**的对齐钉住：将来谁改了其中一边，这里先红。
    """
    decision = select_decision(question_type)
    needs_guidance = needs_guidance_for(question_type)
    assert decision.allow_final_answer is (not needs_guidance)
    assert (decision.hint_level is L1) is needs_guidance


def test_guidance_semantics_are_not_empty() -> None:
    """防止上面的对齐测试因为 GUIDANCE_TYPES 变空而"空转通过"。"""
    assert GUIDANCE_TYPES, "引导类型集合不该为空"
    assert GUIDANCE_TYPES <= set(QUESTION_TYPES)


def test_no_default_starts_at_a_late_hint_level() -> None:
    """初始决策不含 L4 / L6：L4 只在检查学生主动步骤时用，L6 要连续卡住或明确要答案。"""
    starts = {default.hint_level for default in STRATEGY_DEFAULTS.values()}
    assert starts <= {None, L1}
    assert HintLevel.L4_CHECK_STEP not in starts
    assert HintLevel.L6_FULL_SOLUTION not in starts


# ------------------------------------------------------------------ 逐条选择


@pytest.mark.parametrize("question_type", ALL_TYPES)
def test_select_decision_for_every_question_type(question_type: str) -> None:
    decision = select_decision(question_type)
    expected_hint, expected_allow = EXPECTED_DECISION[question_type]
    assert isinstance(decision, TeachingDecision)
    assert decision.strategy is EXPECTED_MAPPING[question_type]
    assert decision.hint_level is expected_hint
    assert decision.allow_final_answer is expected_allow
    assert decision.reason_code == f"question_type:{question_type}"


@pytest.mark.parametrize("question_type", ALL_TYPES)
def test_decision_serialisation_is_stable_and_round_trips(question_type: str) -> None:
    decision = select_decision(question_type)
    payload = decision.to_dict()
    assert set(payload) == {"strategy", "hint_level", "allow_final_answer", "reason_code"}
    assert build_decision(**payload, origin="round_trip") == decision
    assert decision.to_dict() == payload


@pytest.mark.parametrize("question_type", ALL_TYPES)
def test_reason_code_is_a_usable_trace(question_type: str) -> None:
    """原因码要能回答"为什么是这个决策"，且必须满足 V0.6.1 对 reason_code 的约束。"""
    reason_code = select_decision(question_type).reason_code
    assert question_type in reason_code
    assert reason_code == reason_code.strip()
    assert not any(character.isspace() for character in reason_code)
    assert len(reason_code) <= 64


@pytest.mark.parametrize("question_type", ALL_TYPES)
def test_selection_is_deterministic(question_type: str) -> None:
    decisions = [select_decision(question_type) for _ in range(5)]
    assert all(item == decisions[0] for item in decisions)
    assert all(item.to_dict() == decisions[0].to_dict() for item in decisions)


# ------------------------------------------------------------ 未分类与非法输入


def test_unclassified_maps_to_general() -> None:
    """`None`＝还没分类或不需要分类：与 spec 里 `other` 走同一个出口。"""
    decision = select_decision(None)
    assert decision.strategy is TeachingStrategy.GENERAL
    assert decision.hint_level is None
    assert decision.allow_final_answer is True
    assert decision.reason_code == REASON_UNCLASSIFIED
    assert REASON_UNCLASSIFIED != "question_type:other", "两种来源要能区分开"


def test_unclassified_reason_code_is_not_the_other_bucket() -> None:
    assert select_decision(None).reason_code != select_decision("other").reason_code


UNKNOWN_TYPES = [
    "bogus",
    "FACT",
    "Fact",
    "problem-solving",
    "factt",
    " math",
    "math ",
    "",
    "   ",
    "general",
    "unknown",
]


@pytest.mark.parametrize("question_type", UNKNOWN_TYPES)
def test_unknown_question_type_is_rejected(question_type: str) -> None:
    """不认识的名字一律抛错，不会静默落到某个策略上。"""
    with pytest.raises(UnknownQuestionTypeError) as excinfo:
        select_decision(question_type)
    details = excinfo.value.details
    assert details["field"] == "question_type"
    assert details["value"] == question_type
    assert details["allowed"] == sorted(EXPECTED_MAPPING)


@pytest.mark.parametrize("question_type", [123, 1.5, True, False, [], {}, (), object()])
def test_non_string_question_type_is_rejected(question_type: object) -> None:
    with pytest.raises(UnknownQuestionTypeError) as excinfo:
        select_decision(question_type)  # type: ignore[arg-type]
    assert excinfo.value.details["field"] == "question_type"
    assert excinfo.value.details["value"] == type(question_type).__name__


def test_bool_is_not_treated_as_a_question_type() -> None:
    """`isinstance(True, int)` 为真，所以布尔必须单独挡掉，不能当"没给类型"处理。"""
    for value in (True, False):
        with pytest.raises(UnknownQuestionTypeError):
            select_decision(value)  # type: ignore[arg-type]


def test_rejection_does_not_invent_a_new_strategy() -> None:
    """拒绝的边界：错误提示里给出的候选只有那 12 个，枚举也没有被扩过。"""
    with pytest.raises(UnknownQuestionTypeError) as excinfo:
        select_decision("bogus")
    assert excinfo.value.details["allowed"] == sorted(EXPECTED_MAPPING)
    assert len(STRATEGIES) == 9
    assert len(set(EXPECTED_MAPPING.values())) == 9, "12 个问题类型刚好用到全部 9 个策略"
    assert set(EXPECTED_MAPPING.values()) == set(STRATEGIES)


def test_unknown_question_type_error_is_a_teaching_error() -> None:
    """异常要能被统一的结构化处理接住（V0.6.6 接聊天时会靠这个）。"""
    assert issubclass(UnknownQuestionTypeError, TeachingError)
    assert UnknownQuestionTypeError.code == "unknown_question_type"
    assert UnknownQuestionTypeError.status_code == 500


def test_unknown_question_type_error_details_are_structured() -> None:
    with pytest.raises(UnknownQuestionTypeError) as excinfo:
        select_decision("bogus", origin="test-origin")
    error = excinfo.value
    assert error.details["origin"] == "test-origin"
    assert error.code == "unknown_question_type"
    assert isinstance(error.message, str) and error.message


# ------------------------------------------------------------------ 引擎接口


def test_selector_implements_the_teaching_engine_contract() -> None:
    selector = StrategySelector()
    assert isinstance(selector, TeachingEngine)
    assert selector.name == "deterministic_strategy_selector"
    assert StrategySelector.name != TeachingEngine.name
    assert inspect.iscoroutinefunction(StrategySelector.decide) is True


def test_selector_signature_matches_the_engine_contract() -> None:
    parameters = inspect.signature(StrategySelector.decide).parameters
    assert list(parameters) == ["self", "question", "question_type"]
    assert parameters["question_type"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["question_type"].default is None


@pytest.mark.parametrize("question_type", ALL_TYPES)
def test_decide_agrees_with_select_decision(question_type: str) -> None:
    decision = asyncio.run(StrategySelector().decide("随便问一句", question_type=question_type))
    assert decision == select_decision(question_type)


def test_decide_without_a_question_type_falls_back_to_general() -> None:
    decision = asyncio.run(StrategySelector().decide("你好"))
    assert decision == select_decision(None)


def test_decide_rejects_unknown_types_too() -> None:
    with pytest.raises(UnknownQuestionTypeError):
        asyncio.run(StrategySelector().decide("3x+5=20", question_type="bogus"))


def test_question_text_does_not_affect_the_decision_in_this_version() -> None:
    """V0.6.2 只看问题类型：读原文是 V0.6.3（追问识别）的事。

    这条同时是"没有偷偷实现后续版本功能"的证据。
    """
    selector = StrategySelector()
    questions = ["3x+5=20 怎么做", "这道题呢", "完全不会", "答案是多少", ""]
    decisions = [
        asyncio.run(selector.decide(question, question_type="problem_solving")) for question in questions
    ]
    assert all(item == decisions[0] for item in decisions)
    assert decisions[0].hint_level is L1
    assert decisions[0].allow_final_answer is False


def test_selector_is_stateless_across_calls() -> None:
    """同一个实例反复用，结果不变（不是"第一次特殊、之后就漂"）。"""
    selector = StrategySelector()
    first = asyncio.run(selector.decide("a", question_type="concept"))
    for index in range(10):
        assert asyncio.run(selector.decide(f"第 {index} 次", question_type="concept")) == first


# ------------------------------------------------------------------ 边界守卫


def test_selector_has_no_http_calls() -> None:
    for token in ("httpx", "requests", "urllib", "aiohttp"):
        assert token not in SELECTOR_SOURCE, f"选择器不该直接发 HTTP（{token}）"


@pytest.mark.parametrize("module", ["app.llm", "app.api", "app.db", "app.classifier"])
def test_selector_does_not_import_other_subsystems(module: str) -> None:
    """策略选择靠一张固定的表，既不问模型也不读库，也不 import 分类器。"""
    assert f"from {module}" not in SELECTOR_SOURCE
    assert f"import {module}" not in SELECTOR_SOURCE


def test_selector_is_not_a_model_client() -> None:
    """"不得调用真实模型决定固定映射"——这里连模型相关的词都不该出现。"""
    for token in ("openai", "chat/completions", "response_format", "LLMChatOptions", "deepseek"):
        assert token.lower() not in SELECTOR_SOURCE.lower(), f"选择器不该出现 {token}"


def test_selector_does_not_declare_routes() -> None:
    for token in ("APIRouter", "@router", "Depends"):
        assert token not in SELECTOR_SOURCE


def test_selector_declares_no_endpoint_of_its_own(client) -> None:  # type: ignore[no-untyped-def]
    """选择器没有自己的接口。

    V0.6.3 为教学状态开了一个 reset 口子（`app/api/teaching.py`），
    那不是选择器的东西——选择器至今仍是一张纯映射表 + 一个纯函数。
    """
    paths = set(client.get("/openapi.json").json()["paths"])
    assert sorted(path for path in paths if "teaching" in path.lower()) == [
        "/api/sessions/{session_id}/teaching/reset"
    ]


@pytest.mark.parametrize("relative_path", ["api/chat.py", "api/classify.py", "main.py"])
def test_routes_still_do_not_reference_the_teaching_package(relative_path: str) -> None:
    """选择器已就位，但聊天链路还没接（属 V0.6.6）——路由文件里不该出现它。"""
    text = (APP_ROOT / relative_path).read_text(encoding="utf-8")
    for token in ("app.teaching", "StrategySelector", "select_decision", "TeachingDecision"):
        assert token not in text, f"{relative_path} 不该出现 {token}"


@pytest.mark.parametrize(
    "name",
    [
        "QUESTION_TYPE_STRATEGY",
        "REASON_QUESTION_TYPE_PREFIX",
        "REASON_UNCLASSIFIED",
        "STRATEGY_DEFAULTS",
        "StrategyDefault",
        "StrategySelector",
        "UnknownQuestionTypeError",
        "select_decision",
    ],
)
def test_selector_public_surface_is_exported(name: str) -> None:
    import app.teaching as teaching

    assert name in teaching.__all__, f"{name} 应该出现在公开表面里"
    assert hasattr(teaching, name)
