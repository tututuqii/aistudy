"""学习画像的词表与口径（V0.9，唯一来源）。

三件事都只在这里定义一次：

1. **事件类型**（`LearningEventType`）——事件流的取值，落库字符串与领域枚举同源；
2. **知识点粒度**——`(科目, 题型) → 知识点名` 的**确定性映射**。在"统计必须由
   确定性查询产生、不让 LLM 编造"的前提下，唯一可靠的信号就是分类器的
   科目与题型；更细的知识点（如"一元一次方程"）需要模型判断，属于后续版本。
   在 Dashboard 上写清楚粒度，比编一个看起来更细的假知识点诚实得多。
3. **提示等级分桶与"独立完成"口径**——L0-L2 / L3-L4 / L5-L6 是 spec 点名的
   展示分桶；`独立完成 = 低提示（L0-L2）下答对`。

缺失值的处理是**显式的**：科目/题型缺失 → 知识点为 `None`，聚合时进
"未标注"桶；未知事件类型 → `build_learning_event()` 直接拒绝（记录器会记
一条日志并跳过，绝不因为画像写不进去而影响学生正在进行的对话）。
"""

from __future__ import annotations

from enum import Enum

__all__ = [
    "LearningEventType",
    "EVENT_TYPE_LABELS",
    "SUBJECT_LABELS",
    "QUESTION_TYPE_LABELS",
    "HINT_BUCKETS",
    "HINT_BUCKET_LABELS",
    "UNLABELED",
    "knowledge_point_id",
    "knowledge_point_name",
    "hint_bucket",
    "INDEPENDENT_MAX_HINT_LEVEL",
    "INDEPENDENT_COMPLETION_DEFINITION",
    "STUDY_TIME_DEFINITION",
]


class LearningEventType(Enum):
    """学习事件类型（成员名即落库字符串）。

    - `QUESTION`：一次提问（普通问答或错题引导的一轮）；
    - `ANSWER_ATTEMPT`：有确定性对错判定的一轮（学生回答被评估过）；
    - `MISTAKE_CONFIRMED` / `MISTAKE_CORRECTED` / `MISTAKE_ABANDONED`：
      错题分析在确认、订正完成、放弃三个节点留下的记录。
    """

    QUESTION = "question"
    ANSWER_ATTEMPT = "answer_attempt"
    MISTAKE_CONFIRMED = "mistake_confirmed"
    MISTAKE_CORRECTED = "mistake_corrected"
    MISTAKE_ABANDONED = "mistake_abandoned"


EVENT_TYPE_LABELS: dict[str, str] = {
    LearningEventType.QUESTION.value: "提问",
    LearningEventType.ANSWER_ATTEMPT.value: "作答",
    LearningEventType.MISTAKE_CONFIRMED.value: "错题确认",
    LearningEventType.MISTAKE_CORRECTED.value: "错题订正完成",
    LearningEventType.MISTAKE_ABANDONED.value: "错题放弃",
}

#: 科目显示名（与 `app.classifier.taxonomy.SUBJECTS` 一一对应）
SUBJECT_LABELS: dict[str, str] = {
    "math": "数学",
    "chinese": "语文",
    "english": "英语",
    "physics": "物理",
    "chemistry": "化学",
    "biology": "生物",
    "history": "历史",
    "geography": "地理",
    "general": "通用",
}

#: 题型显示名（与 `app.classifier.taxonomy.QUESTION_TYPES` 一一对应）
QUESTION_TYPE_LABELS: dict[str, str] = {
    "fact": "知识记忆",
    "concept": "概念理解",
    "problem_solving": "解题方法",
    "homework": "作业辅导",
    "translation": "词句翻译",
    "writing": "写作表达",
    "writing_review": "作文批改",
    "mistake_analysis": "错题订正",
    "review": "知识梳理",
    "practice": "练习巩固",
    "chat": "学习交流",
    "other": "其他",
}

#: 提示等级分桶（spec 点名的三桶）+ 缺失值桶
HINT_BUCKETS: tuple[tuple[str, int, int], ...] = (
    ("L0-L2", 0, 2),
    ("L3-L4", 3, 4),
    ("L5-L6", 5, 6),
)

HINT_BUCKET_LABELS: dict[str, str] = {
    "L0-L2": "L0-L2（基础提示）",
    "L3-L4": "L3-L4（进阶提示）",
    "L5-L6": "L5-L6（强提示/给答案）",
    "unlabeled": "未标注",
}

#: 缺失值的统一显示名（科目 / 知识点 / 错误类型都走它）
UNLABELED = "未标注"

#: "独立完成"的提示等级上限：L0-L2 算学生自己完成的
INDEPENDENT_MAX_HINT_LEVEL = 2

#: 口径说明（原样出现在 Dashboard API 的 `definitions` 字段里，
#: 让家长看到的数字有定义可依——也是"确定性统计"的一部分）
INDEPENDENT_COMPLETION_DEFINITION = (
    "独立完成比例 = 在低提示（L0-L2）下答对的学生作答数 ÷ 有对错判定的作答数。"
    "没有对错判定的提问不计入分母。"
)
STUDY_TIME_DEFINITION = (
    "今日学习时间 = 今天各次作答的实际耗时之和（模型生成时间），"
    "不足 1 分钟按 1 分钟显示。"
)


def knowledge_point_id(subject: str | None, question_type: str | None) -> str | None:
    """知识点的稳定 id（`科目:题型`）。

    与 `knowledge_point_name()` 同进同出：**能映射出名字才有 id**——
    未知科目/题型既不该编个名字，也不该在词表里留一行没有名字的记录。
    """
    if knowledge_point_name(subject, question_type) is None:
        return None
    assert subject is not None and question_type is not None
    return f"{subject}:{question_type}"


def knowledge_point_name(subject: str | None, question_type: str | None) -> str | None:
    """知识点显示名（如 `数学·解题方法`）。

    未知科目/题型**不编造**：返回 `None`，由聚合层进"未标注"桶。
    """
    if not subject or not question_type:
        return None
    subject_label = SUBJECT_LABELS.get(subject)
    type_label = QUESTION_TYPE_LABELS.get(question_type)
    if subject_label is None or type_label is None:
        return None
    return f"{subject_label}·{type_label}"


def hint_bucket(hint_level: int | None) -> str:
    """提示等级 → 分桶键（缺失 → `unlabeled`）。"""
    if hint_level is None:
        return "unlabeled"
    for name, low, high in HINT_BUCKETS:
        if low <= hint_level <= high:
            return name
    return "unlabeled"
