"""规则分类器与固定测试集。

两件事：

1. **固定测试集**（`tests/data/question_classifier_cases.json`，50 条）——
   跑规则路径，输出**每一条错误案例**，并断言整体符合率达到 V0.5 要求的 85%。
2. 规则表本身的机制（优先级、长关键词加权、兜底路径）。

测试集评估**不依赖模型**：规则路径是纯函数，所以这些用例永远不会因为
llama-server 没起来而失败。
"""

from __future__ import annotations

import asyncio

import pytest

from app.classifier.errors import EmptyQuestionError
from app.classifier.models import SOURCE_FALLBACK, SOURCE_RULE, QuestionClassification
from app.classifier.rules import (
    CONFIDENCE_SUBJECT_ONLY,
    CONFIDENCE_TYPE_ONLY,
    CONFIDENCE_WITH_SUBJECT,
    AMBIGUOUS_MEANING_PATTERNS,
    CONCEPT_DEFINITION_FORMS,
    DIFFICULTY_GRADE_KEYWORDS,
    FACT_VALUE_CUES,
    QUESTION_TYPE_RULES,
    SINGLE_CHAR_KEYWORD_ALLOWLIST,
    SUBJECT_KEYWORDS,
    RuleBasedClassifier,
)
from app.classifier.taxonomy import (
    DIFFICULTIES,
    QUESTION_TYPES,
    SUBJECTS,
    needs_guidance_for,
)
from tests.classifier_cases import MIN_ACCURACY, evaluate, load_cases


def classify(question: str) -> QuestionClassification:
    return asyncio.run(RuleBasedClassifier().classify(question))


# ------------------------------------------------------------ V0.5 验收样例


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
def test_acceptance_samples(question: str, subject: str, question_type: str) -> None:
    """V0.5 验收标准里逐字给出的五条。"""
    result = classify(question)

    assert result.subject == subject, result
    assert result.question_type == question_type, result
    assert result.source == SOURCE_RULE


# ------------------------------------------------------------ 固定测试集


def test_fixed_case_set_is_large_enough() -> None:
    cases = load_cases()

    assert len(cases) >= 30, "V0.5 要求不少于 30 条固定分类测试集"


def test_fixed_case_set_is_well_formed() -> None:
    cases = load_cases()

    assert len({case.id for case in cases}) == len(cases), "样例 id 必须唯一"
    for case in cases:
        assert case.question.strip(), case.id
        assert case.subject in SUBJECTS, case.id
        assert case.question_type in QUESTION_TYPES, case.id
        assert case.difficulty in DIFFICULTIES, case.id
    # 需要模型路径的模糊样例也要有，否则测不出"规则拿不准就让位"的设计
    assert any(case.expect_model for case in cases)


def test_fixed_cases_meet_the_accuracy_requirement() -> None:
    """整体符合率（含无法由规则判定的模糊样例）必须 ≥85%，并打印每条错误。"""
    cases = load_cases()
    classifier = RuleBasedClassifier()
    results = {case.id: asyncio.run(classifier.classify(case.question)) for case in cases}

    report = evaluate(cases, results, include_model_cases=True, title="规则路径 · 全部样例")
    print("\n" + report.format())

    assert report.meets_threshold, "\n" + report.format()
    assert report.accuracy >= MIN_ACCURACY


def test_rules_handle_every_explicit_case() -> None:
    """规则应当处理掉的样例必须**全对**——错一条就是规则表的回归。"""
    cases = load_cases()
    classifier = RuleBasedClassifier()
    results = {case.id: asyncio.run(classifier.classify(case.question)) for case in cases}

    report = evaluate(
        cases, results, include_model_cases=False, title="规则路径 · 仅明确样例"
    )
    print("\n" + report.format())

    assert report.mismatches == (), "\n" + report.format()


def test_fuzzy_cases_are_left_for_the_model() -> None:
    """模糊样例规则路径不做判断（`match()` 返回 None），把机会留给模型。"""
    classifier = RuleBasedClassifier()

    for case in load_cases():
        if not case.expect_model:
            continue
        assert classifier.match(case.question) is None, case.id
        # `classify()` 仍要给出合法结果，只是类型只能是 other
        result = asyncio.run(classifier.classify(case.question))
        assert result.question_type == "other", case.id


# ------------------------------------------------------------ 规则机制


def test_longer_keyword_wins_the_subject() -> None:
    """「化学方程式」比「方程」更specific，不能被数学抢走。"""
    assert classify("帮我配平这个化学方程式").subject == "chemistry"
    assert classify("二氧化碳的化学式是什么").subject == "chemistry"


def test_math_law_keyword_beats_the_generic_formula_word() -> None:
    """「定律」帮助物理压过「公式」这类通用词。"""
    result = classify("欧姆定律的公式是什么")

    assert (result.subject, result.question_type) == ("physics", "fact")


def test_latin_word_without_chinese_subject_signal_means_english() -> None:
    """没有任何中文科目线索、又出现外文词，判英语。"""
    assert classify("apple 是什么意思").subject == "english"
    assert classify("how are you 是什么意思").subject == "english"
    assert classify("'beautiful' 怎么读").subject == "english"


def test_chinese_subject_signal_beats_the_latin_word() -> None:
    """「英语作文」有关键词命中，就不该再走拉丁字母兜底。"""
    assert classify("帮我写一篇英语作文").subject == "english"


def test_bare_arithmetic_expression_is_math() -> None:
    assert classify("3x + 5 = 20").subject == "math"
    assert classify("帮我算一下 125 × 8 等于多少").subject == "math"


def test_problem_solving_beats_homework() -> None:
    """「这道方程怎么做」是解题，不是作业题——顺序写反就会退化。"""
    result = classify("这道方程怎么做")

    assert result.question_type == "problem_solving"


def test_translation_beats_fact() -> None:
    """「是什么意思」必须比「是什么」先匹配。"""
    assert classify("apple 是什么意思").question_type == "translation"
    assert classify("长方形的面积公式是什么").question_type == "fact"


def test_concept_keywords_never_hide_inside_subject_nouns() -> None:
    """「作用」**嵌在**大量学科名词里（光合作用 / 呼吸作用 / 蒸腾作用 / 作用力）。

    它单独出现时是在说"这是哪个名词"，不是在请求讲原理——所以概念规则里
    不许出现任何能嵌进这些名词的关键词。这条比"举一个例子"强：
    任何人往表里塞裸「作用」都会被抓出来。

    「什么是光合作用」本身走 concept 是 V0.6.8 规格 §8.2-2 的要求
    （定义性提问要 EXPLAIN），与这条无关：那条判据来自句式表
    `CONCEPT_DEFINITION_FORMS`，不是来自「作用」。
    """
    nested = (
        keyword
        for _rule_id, question_type, patterns in QUESTION_TYPE_RULES
        if question_type == "concept"
        for keyword in patterns
        if any(keyword in noun for noun in ("光合作用", "呼吸作用", "蒸腾作用", "作用力"))
    )
    assert list(nested) == []

    # 「……是什么」是句式判据，不是关键词判据，两条路径各守各的
    assert classify("光合作用").question_type == "other"
    assert classify("什么是光合作用").question_type == "concept"
    assert classify("光合作用的场所是什么").question_type == "concept"



def test_why_questions_are_concepts() -> None:
    assert classify("为什么三角形的内角和是180度").question_type == "concept"
    assert classify("为什么会有浮力").question_type == "concept"


# ---------------------------------------------------------------- 概念 vs 事实
#
# D-05：规格 §8.2-2 与 §15-3 要求定义性提问走 EXPLAIN。它与"查一个确定的值"
# 表面同形（「什么是质数」/「周长公式是什么」），所以判据是
# `CONCEPT_DEFINITION_FORMS` + `FACT_VALUE_CUES` 的否定条件，不是顺序。


@pytest.mark.parametrize(
    ("question", "question_type"),
    [
        # 定义性提问 → concept
        ("什么是质数？", "concept"),
        ("语文里的比喻是什么？", "concept"),
        ("物理里的力是什么？", "concept"),
        ("蒸发是什么意思？", "concept"),
        ("生态系统是什么意思？", "concept"),
        ("分母表示什么？", "concept"),
        ("英语的一般过去时是做什么的？", "concept"),
        # 问的是一个**确定的值**（固定表述）→ 仍是 fact
        ("长方形面积公式是什么", "fact"),
        ("圆的周长公式是什么", "fact"),
        ("二氧化碳的化学式是什么", "fact"),
        ("勾股定理是什么", "fact"),
        ("《背影》的中心思想是什么", "fact"),
        ("法国的首都是哪里", "fact"),
        ("一小时有多少分钟？", "fact"),
        # 问的是外文词 → 译法或形式，不是概念讲解
        ("apple 是什么意思", "translation"),
        ("child 的复数是什么？", "fact"),
        ("go 的过去式是什么？", "fact"),
        # 句式里没有真实术语时不下结论（也是"每条关键词单独命中自己那条规则"的前提）
        ("什么是", "fact"),
        ("是什么", "fact"),
        ("的意思是什么", "translation"),
    ],
)
def test_definitional_questions_are_concepts_not_facts(
    question: str, question_type: str
) -> None:
    assert classify(question).question_type == question_type


def test_definition_form_never_overrides_an_explicit_intent() -> None:
    """概念句式只改 `fact` / `translation` 的结论，不越过任何一条意图规则。"""
    assert classify("这道方程怎么做：3x + 5 = 20").question_type == "problem_solving"
    assert classify("给我出五道分数题").question_type == "practice"
    assert classify("帮我修改这篇作文").question_type == "writing_review"
    assert classify("我算 1/2+1/3=2/5，最早错在哪一步？").question_type == "mistake_analysis"
    assert classify("帮我复习一下这章的知识点").question_type == "review"


@pytest.mark.parametrize("cue", FACT_VALUE_CUES)
def test_value_cues_shadow_the_definition_forms(cue: str) -> None:
    """带值查询信号时概念句式必须闭嘴，否则「周长公式是什么」会被讲成概念。"""
    assert classify(f"这个{cue}是什么").question_type == "fact"


def test_translation_keywords_are_not_all_ambiguous() -> None:
    """只有「是什么意思」这类"问含义"的句式能被概念改写；明确的译法关键词不许被抢。"""
    assert classify("光合作用的英文意思是什么").question_type == "translation"
    assert classify("这个词的词义是什么").question_type == "translation"
    assert classify("蒸发是什么意思？").question_type == "concept"
    assert set(AMBIGUOUS_MEANING_PATTERNS) <= {
        pattern
        for rule_id, question_type, patterns in QUESTION_TYPE_RULES
        if question_type == "translation"
        for pattern in patterns
    }, "含义句式必须是 translation 规则的成员"


def test_definition_forms_are_matched_longest_first() -> None:
    """短句式不许排在它能包含的长句式前面（「是什么」排在「是什么意思」前就会吃掉术语）。"""
    for index, form in enumerate(CONCEPT_DEFINITION_FORMS):
        earlier = CONCEPT_DEFINITION_FORMS[:index]
        shadowed = [other for other in earlier if other in form]
        assert shadowed == [], f"{form!r} 会被更短的 {shadowed} 先吃掉"


# ------------------------------------------------------------- 明确意图的关键词


@pytest.mark.parametrize(
    ("question", "question_type"),
    [
        # 列式 / 求法 = 解题，即使句子里有"多少千米"这种 fact 关键词
        ("一辆车 3 小时行 120 千米，平均每小时多少千米？教我列式。", "problem_solving"),
        ("长方形长 8 厘米、宽 5 厘米，面积怎么求？", "problem_solving"),
        ("8、10、12 的平均数怎么求？", "problem_solving"),
        # 老师在作业上的标记 = 错题分析（答案权限必须留在"不给最终答案"那一侧）
        ("我写 He go to school yesterday. 老师圈出了 go，为什么？", "mistake_analysis"),
        # 请看一看我写的这段文字 = 批改
        ("请帮我检查这句英文：He go to school yesterday.", "writing_review"),
        ("“风很大，树在摇。”这句话怎样写得更生动？", "writing_review"),
        # 我要写 = 写作，即使后面提到"提纲"
        ("我想写一封感谢老师的信，先教我怎么列提纲。", "writing"),
        ("我要写《春天来了》，但不知道写什么。", "writing"),
    ],
)
def test_explicit_intent_keywords_win(question: str, question_type: str) -> None:
    assert classify(question).question_type == question_type



def test_practice_wins_over_problem_solving_when_asking_for_exercises() -> None:
    assert classify("给我出五道分数题").question_type == "practice"
    assert classify("给我出三道地理题").question_type == "practice"


@pytest.mark.parametrize(
    ("question", "difficulty"),
    [
        ("小学五年级的分数应用题怎么做", "elementary"),
        ("初三的化学方程式怎么配平", "junior"),
        ("高一物理的动能定理是什么", "senior"),
        ("这道方程怎么做", "unknown"),
    ],
)
def test_difficulty_comes_from_explicit_grade(question: str, difficulty: str) -> None:
    assert classify(question).difficulty == difficulty


def test_conflicting_grade_signal_falls_back_to_unknown() -> None:
    """同时提到初中和高中说明信息矛盾，宁可 unknown 也不猜一个。"""
    assert classify("初中和高中的数学题有什么区别").difficulty == "unknown"


# ------------------------------------------------------------ 兜底与契约


def test_unmatched_question_uses_safe_fallback() -> None:
    result = classify("嗯")

    assert result.subject == "general"
    assert result.question_type == "other"
    assert result.difficulty == "unknown"
    assert result.source == SOURCE_FALLBACK
    assert result.fallback_reason == "规则未命中"
    assert result.confidence == 0.0


def test_known_subject_without_intent_keeps_the_subject() -> None:
    """判不出意图但科目明确时，给出 math/other 比 general/other 更有信息量。"""
    result = classify("圆的面积")

    assert (result.subject, result.question_type) == ("math", "other")
    assert result.source == SOURCE_RULE
    assert result.confidence == CONFIDENCE_SUBJECT_ONLY


def test_confidence_reflects_how_much_was_resolved() -> None:
    assert classify("这道方程怎么做").confidence == CONFIDENCE_WITH_SUBJECT
    assert classify("帮我复习一下这章的知识点").confidence == CONFIDENCE_TYPE_ONLY
    assert classify("圆的面积").confidence == CONFIDENCE_SUBJECT_ONLY


def test_matched_field_names_the_rule() -> None:
    result = classify("这道方程怎么做")

    assert result.matched.endswith("r-type-problem-solving")


@pytest.mark.parametrize("question", ["", "   ", "\n\t "])
def test_blank_question_is_rejected(question: str) -> None:
    """空问题不是"分类失败"，是调用方给错了输入，必须明确报出来。"""
    with pytest.raises(EmptyQuestionError):
        classify(question)


def test_every_pattern_alone_hits_its_own_rule() -> None:
    """每条关键词单独出现时，都必须命中它所属的那条规则。

    这一条专抓"顺序写反"：例如 `你是谁` 落在 `fact` 后面就会被 `谁` 抢走，
    或者新加的关键词其实被更靠前的规则遮住了。
    """
    classifier = RuleBasedClassifier()

    for rule_id, question_type, patterns in QUESTION_TYPE_RULES:
        for pattern in patterns:
            result = asyncio.run(classifier.classify(pattern))
            assert result.question_type == question_type, (
                f"{rule_id} 的关键词 {pattern!r} 被判成了 {result.question_type}"
            )


def test_chat_greetings_are_not_stolen_by_fact() -> None:
    """回归：`你是谁` / `你叫什么` 含 fact 关键词，不能被事实问答抢走。"""
    assert classify("你是谁").question_type == "chat"
    assert classify("谢谢").question_type == "chat"
    assert classify("他叫什么名字").question_type == "fact"


def test_needs_guidance_matches_the_taxonomy_for_every_rule() -> None:
    """规则产出的 needs_guidance 必须与词表一致（不能各写一份）。"""
    classifier = RuleBasedClassifier()

    for _rule_id, question_type, patterns in QUESTION_TYPE_RULES:
        for pattern in patterns:
            result = asyncio.run(classifier.classify(pattern))
            assert result.needs_guidance is needs_guidance_for(result.question_type)
            assert result.needs_guidance is needs_guidance_for(question_type) or (
                result.question_type != question_type
            )


def test_rule_tables_do_not_contain_ambiguous_single_character_keywords() -> None:
    """单字关键词误判远多于命中（力/圆/功/题），只允许白名单里的例外。"""
    offenders = [
        f"{subject}:{keyword}"
        for subject, keywords in SUBJECT_KEYWORDS.items()
        for keyword in keywords
        if len(keyword) == 1 and keyword not in SINGLE_CHAR_KEYWORD_ALLOWLIST
    ]

    assert offenders == []
    assert len(SINGLE_CHAR_KEYWORD_ALLOWLIST) <= 3, "白名单不允许随手扩大"


def test_single_char_allowlist_entries_are_actually_used() -> None:
    """白名单里躺着已经删掉的关键词，只会误导后来的人。"""
    used = {
        keyword
        for keywords in SUBJECT_KEYWORDS.values()
        for keyword in keywords
        if len(keyword) == 1
    }

    assert used == set(SINGLE_CHAR_KEYWORD_ALLOWLIST)


def test_grade_keyword_table_covers_three_levels() -> None:
    assert set(DIFFICULTY_GRADE_KEYWORDS) == {"elementary", "junior", "senior"}
