"""V0.6.8 冻结基线：普通教学案例的**确定性**端到端断言。

spec（V0.6.8）："建立不少于 50 个普通教学案例，覆盖事实、概念、数学、英语、
作文、错误分析和练习生成"，且"确定性测试不得依赖网络或真实 Qwen"。

所以这里的每一层都是确定性的：

```text
学生一句话
→ RuleBasedClassifier（规则命中，零模型调用）
→ select_decision（纯函数映射表）
→ TeachingPromptCompiler（纯字符串装配）
```

并用一个**一被调用就抛异常**的假模型客户端证明：这些案例从头到尾
不需要模型参与——谁把"明确样例"推给模型，这条测试立刻红。
"""

from __future__ import annotations

import asyncio

import pytest

from app.classifier.base import QuestionClassifier
from app.classifier.rules import RuleBasedClassifier
from app.classifier.service import HybridQuestionClassifier
from app.classifier.taxonomy import subject_label
from app.llm.base import LLMChatOptions, LLMClient, LLMReply, LLMStreamDelta
from app.teaching.compiler import (
    ANSWER_FORBIDDEN_CLAUSE,
    STRATEGY_DIRECTIVES,
    TeachingPromptCompiler,
)
from app.teaching.selector import select_decision
from app.teaching.taxonomy import TeachingStrategy
from tests.teaching_cases import REQUIRED_CATEGORIES, load_teaching_cases

CASES = load_teaching_cases()


class ExplodingClient(LLMClient):
    """一被调用就抛异常——证明这些案例根本轮不到模型。"""

    provider = "exploding"
    model_name = "should-never-be-called"

    async def chat(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> LLMReply:
        raise AssertionError(f"确定性案例调用了模型：{message[:60]}")

    async def astream(  # type: ignore[override]
        self, message: str, *, options: LLMChatOptions | None = None
    ):
        raise AssertionError(f"确定性案例调用了流式模型：{message[:60]}")
        yield LLMStreamDelta()  # pragma: no cover


# --------------------------------------------------------------------- 目录自洽


def test_catalog_has_at_least_50_cases() -> None:
    assert len(CASES) >= 50


def test_catalog_covers_every_required_category() -> None:
    categories = {case.category for case in CASES}

    assert REQUIRED_CATEGORIES <= categories


def test_catalog_expectations_match_the_v062_spec_table() -> None:
    """目录里钉死的期望必须与 V0.6.2 规格表逐条一致（防手滑）。"""
    expected = {
        "fact": ("DIRECT", None, True),
        "translation": ("DIRECT", None, True),
        "concept": ("EXPLAIN", None, True),
        "problem_solving": ("GUIDED_PROBLEM_SOLVING", "L1_DIRECTION", False),
        "homework": ("GUIDED_PROBLEM_SOLVING", "L1_DIRECTION", False),
        "mistake_analysis": ("MISTAKE_ANALYSIS", "L1_DIRECTION", False),
        "writing_review": ("WRITING_REVIEW", "L1_DIRECTION", False),
        "writing": ("WRITING_COACH", None, True),
        "review": ("REVIEW", None, True),
        "practice": ("PRACTICE", None, True),
        "chat": ("GENERAL", None, True),
        "other": ("GENERAL", None, True),
    }

    for case in CASES:
        assert case.question_type in expected, case.message
        assert (case.strategy, case.hint_level, case.allow_final_answer) == expected[
            case.question_type
        ], case.message


def test_catalog_messages_are_unique() -> None:
    messages = [case.message for case in CASES]

    assert len(messages) == len(set(messages))


# --------------------------------------------------------------------- 逐条冻结


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.message[:24])
def test_case_is_deterministic_end_to_end(case) -> None:  # type: ignore[no-untyped-def]
    """规则命中 → 选择器 → 编译器，三层都必须给出目录钉死的结果。"""
    # 1) 规则分类器直接命中，且类型与目录一致
    matched = RuleBasedClassifier().match(case.message)
    assert matched is not None, f"这条案例已经不再被规则命中：{case.message}"
    assert matched.question_type == case.question_type

    # 2) 选择器给出目录钉死的策略 / 提示等级 / 答案权限
    decision = select_decision(matched.question_type)
    assert decision.strategy.name == case.strategy
    assert (
        None if decision.hint_level is None else decision.hint_level.name
    ) == case.hint_level
    assert decision.allow_final_answer is case.allow_final_answer

    # 3) 编译器把决策翻译成人话：策略指令在场，答案权限只有一处渲染
    compiled = TeachingPromptCompiler().compile(
        decision,
        case.message,
        subject_label=subject_label(matched.subject),
    )
    directive = STRATEGY_DIRECTIVES[TeachingStrategy[case.strategy]]
    assert directive.instruction in compiled.system_prompt
    if decision.allow_final_answer:
        assert ANSWER_FORBIDDEN_CLAUSE not in compiled.system_prompt
    else:
        assert ANSWER_FORBIDDEN_CLAUSE in compiled.system_prompt


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.message[:24])
def test_case_never_reaches_the_model(case) -> None:  # type: ignore[no-untyped-def]
    """混合分类器 + 一碰就炸的假客户端：整条链跑完模型一次都没被调。"""
    classifier = HybridQuestionClassifier(RuleBasedClassifier(), ExplodingClient())

    classification = asyncio.run(classifier.classify(case.message))

    assert classification.question_type == case.question_type


def test_catalog_stays_deterministic_when_the_model_is_down() -> None:
    """把假客户端换成"恒连不上"的实现也一样：规则命中时不需要模型可用。"""
    from app.llm.errors import LLMUnavailableError

    class DownClient(ExplodingClient):
        async def chat(  # type: ignore[override]
            self, message: str, *, options: LLMChatOptions | None = None
        ) -> LLMReply:
            raise LLMUnavailableError("模型没起来")

    classifier = HybridQuestionClassifier(RuleBasedClassifier(), DownClient())

    for case in CASES:
        classification = asyncio.run(classifier.classify(case.message))
        assert classification.question_type == case.question_type
