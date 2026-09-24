"""V0.6.8「普通教学案例」固定测试集的加载器。

数据文件：`tests/data/teaching_cases.json`（59 条，生成方式见该文件的 note 与
当日工作日志）。每条案例都满足：

1. **规则分类器直接命中**——确定性测试不得依赖网络或真实 Qwen；
2. 教学期望（策略 / 初始提示等级 / 答案权限）按 V0.6.2 规格表**手工钉死**，
   不从代码反读——将来改了映射表，测试会红，必须人工复核后再更新目录。

覆盖 spec 点名的七个方面：事实、概念、数学、英语、作文、错误分析、练习生成
（另含复习、闲聊）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"

#: spec 点名必须覆盖的七个方面
REQUIRED_CATEGORIES = {"事实", "概念", "数学", "英语", "作文", "错误分析", "练习生成"}

#: 目录要求的最少条数（V0.6.8 spec：不少于 50 个）
MIN_CASES = 50


@dataclass(frozen=True)
class TeachingCase:
    """一条教学案例：一句话 + 它必须得到的教学决策。"""

    category: str
    message: str
    subject: str
    question_type: str
    strategy: str
    hint_level: str | None
    allow_final_answer: bool
    note: str


def load_teaching_cases() -> tuple[TeachingCase, ...]:
    """读入全部案例；文件缺失或条数不足时**响亮地失败**。"""
    path = DATA_DIR / "teaching_cases.json"
    if not path.is_file():
        raise FileNotFoundError("teaching_cases.json 不见了：这是 V0.6.8 的冻结基线，不能丢")
    payload = json.loads(path.read_text(encoding="utf-8"))
    cases = []
    for item in payload["cases"]:
        cases.append(
            TeachingCase(
                category=item["category"],
                message=item["message"],
                subject=item["subject"],
                question_type=item["question_type"],
                strategy=item["strategy"],
                hint_level=item["hint_level"],
                allow_final_answer=item["allow_final_answer"],
                note=item.get("note", ""),
            )
        )
    if len(cases) < MIN_CASES:
        raise AssertionError(f"教学案例只剩 {len(cases)} 条，低于 spec 要求的 {MIN_CASES} 条")
    return tuple(cases)
