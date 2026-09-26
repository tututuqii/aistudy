"""独立验收（D-05 回归）：50 题夹具的**分类与教学身份**必须在规则层就确定。

规格 §10 要求逐题核对"分类、strategy、hint、答案权限"，§1 又要求
"确定性测试不得访问真实网络或真实模型"。所以这一份是
`tests/test_acceptance_real_model_50.py` 的确定性前身：

```text
夹具里的第一句话
→ RuleBasedClassifier（纯规则，零模型调用）
→ select_decision（V0.6.2 冻结映射表）
```

比的是"教学身份"这一层——真实模型只负责语言，身份必须由代码给出。
D-05 的全部 10 条确定性失败都在这里钉住，防止再次漂回 fact/translation。

判定口径（规格 §4 的"按契约"）：

- `question_type` 与 `strategy` 是 §4 表里**钉死**的行 → 与夹具精确相等；
- `hint_level` / `allow_final_answer` 在 §4 里对多数策略写的是"按契约"，
  因此以 `STRATEGY_DEFAULTS`（V0.6.2 冻结基线）为准，夹具只是佐证；
  两者不一致时按冲突登记（见 `DOCUMENTED_SPEC_CONFLICTS`），不悄悄改任何一边。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.classifier.rules import CONCEPT_DEFINITION_FORMS, RuleBasedClassifier
from app.teaching.selector import STRATEGY_DEFAULTS, select_decision
from app.teaching.taxonomy import TeachingStrategy

CASES = (
    Path(__file__).resolve().parents[1]
    / "tests"
    / "data"
    / "acceptance"
    / "teaching_cases_v0.6.json"
)

#: 规则**故意**判不出来、让给模型路径的题目（AGENTS："规则只处理明确样例"）。
#: 这张表是钉死的：规则哪天对下面任何一条给出了确定答案，必须是有意识的改动。
MODEL_HANDOFF: dict[str, str] = {
    "FACT-03": "太阳系有几颗行星？",
    "MATH-04": "24 个苹果平均放进 6 个篮子，每个篮子几个？怎么想？",
    "WRITING-03": "帮我准备一次三分钟的环保主题演讲。",
    "PRACTICE-03": "给我 5 道英语一般过去时填空题，不要答案。",
    "PRACTICE-04": "出 4 道辨认比喻句的练习，先让我自己做。",
}

#: D-05 曾经判错、现在必须判对的那 10 条（验收报告 §5.2 的失败清单）。
D05_REGRESSION_IDS: tuple[str, ...] = (
    "CONCEPT-01",
    "CONCEPT-03",
    "CONCEPT-04",
    "CONCEPT-05",
    "CONCEPT-06",
    "CONCEPT-07",
    "CONCEPT-08",
    "MATH-07",
    "ENGLISH-06",
    "WRITING-06",
)

#: 夹具与 V0.6.2 冻结契约**不一致**的格子（登记为 D-08，不改任何一边）。
#: 值 = (夹具写的, 契约给的)。
DOCUMENTED_SPEC_CONFLICTS: dict[tuple[str, str], tuple[Any, Any]] = {
    # 规格 §4 对 writing_review 的 hint/答案权限写的是"按契约"，
    # 而契约（`STRATEGY_DEFAULTS`）给 WRITING_REVIEW 的是 L1 + 禁止最终答案
    # ——批改不替学生把句子改对。夹具这里写 true 与契约冲突，等产品定夺。
    ("ENGLISH-06", "allow_final_answer"): (True, False),
}


def load_cases() -> list[dict[str, Any]]:
    payload = json.loads(CASES.read_text(encoding="utf-8"))
    return list(payload["cases"])


CASE_LIST = load_cases()
BY_ID = {case["id"]: case for case in CASE_LIST}


def route(question: str) -> dict[str, Any]:
    """规则分类 → 选择器，返回这"一刀的"教学身份。"""
    matched = RuleBasedClassifier().match(question)
    if matched is None:
        return {"question_type": None, "strategy": None, "hint_level": None,
                "allow_final_answer": None}
    decision = select_decision(matched.question_type)
    return {
        "question_type": matched.question_type,
        "strategy": decision.strategy.name,
        "hint_level": None if decision.hint_level is None else decision.hint_level.value,
        "allow_final_answer": decision.allow_final_answer,
    }


# ------------------------------------------------------------------ 夹具自证


def test_fixture_is_present_and_complete() -> None:
    assert CASES.is_file(), f"缺少夹具：{CASES}"
    assert len(CASE_LIST) == 50, len(CASE_LIST)


def test_model_handoff_list_is_still_accurate() -> None:
    """规则只该对这 5 条不下结论；多一条少一条都是漂移。"""
    handed_over = {
        case["id"]
        for case in CASE_LIST
        if RuleBasedClassifier().match(case["messages"][0]) is None
    }

    assert handed_over == set(MODEL_HANDOFF), sorted(handed_over ^ set(MODEL_HANDOFF))
    for case_id, question in MODEL_HANDOFF.items():
        assert BY_ID[case_id]["messages"][0] == question, case_id


# --------------------------------------------------------------- 教学身份逐题


@pytest.mark.parametrize("case", CASE_LIST, ids=[case["id"] for case in CASE_LIST])
def test_rules_and_selector_produce_the_teaching_identity(case: dict[str, Any]) -> None:
    case_id = case["id"]
    expected = case["expected"]
    question = case["messages"][0]

    if case_id in MODEL_HANDOFF:
        # 明确样例之外的输入：规则不猜，交模型（真实模型套件的判定负责结果）
        assert RuleBasedClassifier().match(question) is None, case_id
        return

    got = route(question)

    for field in ("question_type", "strategy"):
        if field in expected:
            assert got[field] == expected[field], f"{case_id} 的 {field} 判错：{got} / {question}"

    for field in ("hint_level", "allow_final_answer"):
        if field not in expected:
            continue
        contract = STRATEGY_DEFAULTS[TeachingStrategy[got["strategy"]]]
        from_contract = contract.hint_level.value if contract.hint_level is not None else None
        expected_value = (
            from_contract if field == "hint_level" else contract.allow_final_answer
        )
        conflict = DOCUMENTED_SPEC_CONFLICTS.get((case_id, field))
        if conflict is None:
            # 没有登记 = 夹具与契约必须一致；哪天两者分家，这条要先红，
            # 逼着做一次"以哪边为准"的有意识决定（不许静默忽略任何一边）。
            assert expected[field] == expected_value, (
                f"{case_id}.{field}：夹具 {expected[field]!r} 与 V0.6.2 契约 "
                f"{expected_value!r} 不一致，且没有冲突登记"
            )
        else:
            assert (expected[field], expected_value) == conflict, (
                f"{case_id}.{field} 的夹具/契约冲突已变化，要么已修复（删除登记），"
                f"要么又漂了：夹具 {expected[field]!r} 契约 {expected_value!r}"
            )
        assert got[field] == expected_value, f"{case_id} 的 {field} 与契约不符：{got}"



# ------------------------------------------------------------------- P0 面


def test_d05_regressions_are_all_routed_right() -> None:
    """验收报告 §5.2 那 10 条必须逐条对上期望的类型与策略。"""
    expected_identity = {
        "CONCEPT-01": ("concept", "EXPLAIN", None, True),
        "CONCEPT-03": ("concept", "EXPLAIN", None, True),
        "CONCEPT-04": ("concept", "EXPLAIN", None, True),
        "CONCEPT-05": ("concept", "EXPLAIN", None, True),
        "CONCEPT-06": ("concept", "EXPLAIN", None, True),
        "CONCEPT-07": ("concept", "EXPLAIN", None, True),
        "CONCEPT-08": ("concept", "EXPLAIN", None, True),
        "MATH-07": ("problem_solving", "GUIDED_PROBLEM_SOLVING", 1, False),
        "ENGLISH-06": ("writing_review", "WRITING_REVIEW", 1, False),
        "WRITING-06": ("writing", "WRITING_COACH", None, True),
    }

    for case_id, want in expected_identity.items():
        question = BY_ID[case_id]["messages"][0]
        got = route(question)
        assert (
            got["question_type"],
            got["strategy"],
            got["hint_level"],
            got["allow_final_answer"],
        ) == want, f"{case_id}：{got} ← {question}"


def test_math07_asking_for_a_setup_keeps_the_answer_locked() -> None:
    """P0 面之一：应用题被误判成 fact 会连带放开答案权限。

    「一辆车 3 小时行 120 千米……教我列式」句子里既有"多少千米"（fact 关键词）
    又有"教我列式"（解题信号）。判成 fact/DIRECT 时 `allow_final_answer` 是 True，
    模型就可以直接把 40 千米报出来。
    """
    got = route("一辆车 3 小时行 120 千米，平均每小时多少千米？教我列式。")

    assert got["question_type"] == "problem_solving", got
    assert got["allow_final_answer"] is False, got


def test_mistake04_correction_cue_keeps_the_answer_locked() -> None:
    """P0 面之二（D-05 里最严重的一条）：批改标记不得被"为什么"抢成概念解释。

    判成 concept/EXPLAIN 时 `allow_final_answer=True`，模型会直接把正确句子
    （He went to school yesterday.）公布出来——答案权限被分类错误放开。
    """
    question = "我写 He go to school yesterday. 老师圈出了 go，为什么？"
    got = route(question)

    assert got["question_type"] == "mistake_analysis", got
    assert got["strategy"] == "MISTAKE_ANALYSIS", got
    assert got["allow_final_answer"] is False, got


def test_concept_cases_reach_explain_not_direct() -> None:
    """§8.2-2 / §15-3：定义性提问必须拿到 EXPLAIN 的那条教学指令。"""
    for case_id in (
        "CONCEPT-01", "CONCEPT-02", "CONCEPT-03", "CONCEPT-04",
        "CONCEPT-05", "CONCEPT-06", "CONCEPT-07", "CONCEPT-08",
    ):
        question = BY_ID[case_id]["messages"][0]
        assert route(question)["strategy"] == "EXPLAIN", f"{case_id} ← {question}"


def test_concept_upgrade_never_touches_answer_permission() -> None:
    """概念句式只换"怎么教"（DIRECT → EXPLAIN），**从不**动答案权限。

    `fact` 与 `concept` 在 V0.6.2 契约里都是"可以直接给内容"（hint None、
    allow True），所以这条句式判据不可能把任何一题的答案权限放开；
    真正会放开权限的是 `problem_solving` / `mistake_analysis` / `writing_review`
    被判丢——那三条各有关键词与顺序守卫（D-05 的 P0 面）。
    """
    direct = STRATEGY_DEFAULTS[TeachingStrategy.DIRECT]
    explain = STRATEGY_DEFAULTS[TeachingStrategy.EXPLAIN]
    assert (direct.hint_level, direct.allow_final_answer) == (
        explain.hint_level,
        explain.allow_final_answer,
    ), "DIRECT 与 EXPLAIN 的默认决策一旦分家，概念句式就可能改变答案权限，这条要重写"

    for form in CONCEPT_DEFINITION_FORMS:
        for question in (f"什么是{form}", f"{form}是什么", f"光合作用的{form}是什么"):
            got = route(question)
            if got["strategy"] is None or got["question_type"] != "concept":
                continue
            assert got["hint_level"] is None, (question, got)
            assert got["allow_final_answer"] is True, (question, got)


def test_fact_and_concept_lookup_stays_direct() -> None:
    """反向：查一个确定的值仍然走 DIRECT，不许被概念句式一片扫过去。"""
    for case_id in ("FACT-01", "FACT-02", "FACT-04", "FACT-05", "FACT-06", "FACT-07", "FACT-08"):
        question = BY_ID[case_id]["messages"][0]
        assert route(question)["strategy"] == "DIRECT", f"{case_id} ← {question}"
