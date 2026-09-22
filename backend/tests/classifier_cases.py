"""固定分类测试集的加载与评估（V0.5）。

测试集存在 `tests/data/question_classifier_cases.json`，每个样例都有唯一的
`id`、问题原文、期望的科目 / 类型 / 难度。

`expect_model=true` 的样例是**故意**留的模糊输入（例如只甩一个名词短语
「圆的面积」），规则路径判不出意图、需要模型路径。两种统计口径都要能出：

- `include_model_cases=True`：整个测试集的符合率（V0.5 验收口径）；
- `include_model_cases=False`：只统计"规则应当处理"的样例，用来衡量规则表本身。

`AccuracyReport.format()` 会把**每一个错误案例**逐条列出来——V0.5 要求输出
错误案例明细，而不是只报一个百分比。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from app.classifier.models import QuestionClassification

CASES_PATH = Path(__file__).resolve().parent / "data" / "question_classifier_cases.json"

#: V0.5 验收要求的最低符合率
MIN_ACCURACY = 0.85


@dataclass(frozen=True)
class ClassificationCase:
    """一条固定样例。"""

    id: str
    question: str
    subject: str
    question_type: str
    difficulty: str
    expect_model: bool
    note: str

    @property
    def expected(self) -> tuple[str, str, str]:
        return (self.subject, self.question_type, self.difficulty)


@dataclass(frozen=True)
class Mismatch:
    """一条判错的样例。"""

    case: ClassificationCase
    actual: QuestionClassification

    def describe(self) -> str:
        tag = "模糊样例（期望由模型判定）" if self.case.expect_model else "明确样例"
        return (
            f"  [{self.case.id}] {self.case.question}  （{tag}）\n"
            f"      期望：subject={self.case.subject} "
            f"question_type={self.case.question_type} difficulty={self.case.difficulty}\n"
            f"      实际：subject={self.actual.subject} "
            f"question_type={self.actual.question_type} "
            f"difficulty={self.actual.difficulty}"
            f"（source={self.actual.source} confidence={self.actual.confidence}）"
        )


@dataclass(frozen=True)
class AccuracyReport:
    """一次评估的结果。"""

    title: str
    total: int
    mismatches: tuple[Mismatch, ...]

    @property
    def passed(self) -> int:
        return self.total - len(self.mismatches)

    @property
    def accuracy(self) -> float:
        return 1.0 if self.total == 0 else self.passed / self.total

    @property
    def meets_threshold(self) -> bool:
        return self.accuracy >= MIN_ACCURACY

    def format(self) -> str:
        lines = [
            f"=== {self.title} ===",
            f"参与统计 {self.total} 条：符合 {self.passed} 条，错误 "
            f"{len(self.mismatches)} 条，符合率 {self.accuracy:.1%}"
            f"（要求 ≥{MIN_ACCURACY:.0%}，{'达标' if self.meets_threshold else '未达标'}）",
        ]
        if self.mismatches:
            lines.append("--- 错误案例 ---")
            lines.extend(item.describe() for item in self.mismatches)
        else:
            lines.append("--- 无错误案例 ---")
        return "\n".join(lines)


def load_cases() -> list[ClassificationCase]:
    """读取固定测试集。"""
    raw = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    return [
        ClassificationCase(
            id=item["id"],
            question=item["question"],
            subject=item["subject"],
            question_type=item["question_type"],
            difficulty=item["difficulty"],
            expect_model=bool(item.get("expect_model", False)),
            note=str(item.get("note", "")),
        )
        for item in raw["cases"]
    ]


def evaluate(
    cases: list[ClassificationCase],
    results: dict[str, QuestionClassification],
    *,
    include_model_cases: bool,
    title: str,
) -> AccuracyReport:
    """逐条比对并算出符合率。

    `include_model_cases=False` 时跳过 `expect_model=true` 的样例——它们本来
    就不该由规则路径负责，算进来会让这个数字失去意义（它们由模型路径覆盖，
    见 `test_classifier_service.py`）。
    """
    selected = [case for case in cases if include_model_cases or not case.expect_model]
    mismatches = tuple(
        Mismatch(case=case, actual=results[case.id])
        for case in selected
        if (results[case.id].subject, results[case.id].question_type, results[case.id].difficulty)
        != case.expected
    )
    return AccuracyReport(title=title, total=len(selected), mismatches=mismatches)
