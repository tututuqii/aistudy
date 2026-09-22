"""问题分类的固定词表：枚举、中文名，以及「类别 → 是否需要引导」的推导。

这是全仓库**唯一**定义分类类别的文件。提示词、枚举校验、规则表、测试集
都从这里取值，避免同一套类别在四个地方各写一份、然后慢慢跑偏。

V0.5 的边界
-----------
这里的类别**只用于标注**，不参与回答策略：本版本没有任何代码会读分类结果
去改变给学生的回答方式（详见 `app/classifier/__init__.py`）。
"""

from __future__ import annotations

# ---------------------------------------------------------------- 科目


SUBJECT_MATH = "math"
SUBJECT_CHINESE = "chinese"
SUBJECT_ENGLISH = "english"
SUBJECT_PHYSICS = "physics"
SUBJECT_CHEMISTRY = "chemistry"
SUBJECT_BIOLOGY = "biology"
SUBJECT_HISTORY = "history"
SUBJECT_GEOGRAPHY = "geography"
SUBJECT_GENERAL = "general"

#: 科目枚举。顺序即"打平时"的优先级（靠前的优先）。
SUBJECTS: tuple[str, ...] = (
    SUBJECT_MATH,
    SUBJECT_CHINESE,
    SUBJECT_ENGLISH,
    SUBJECT_PHYSICS,
    SUBJECT_CHEMISTRY,
    SUBJECT_BIOLOGY,
    SUBJECT_HISTORY,
    SUBJECT_GEOGRAPHY,
    SUBJECT_GENERAL,
)

SUBJECT_LABELS: dict[str, str] = {
    SUBJECT_MATH: "数学",
    SUBJECT_CHINESE: "语文",
    SUBJECT_ENGLISH: "英语",
    SUBJECT_PHYSICS: "物理",
    SUBJECT_CHEMISTRY: "化学",
    SUBJECT_BIOLOGY: "生物",
    SUBJECT_HISTORY: "历史",
    SUBJECT_GEOGRAPHY: "地理",
    SUBJECT_GENERAL: "通用",
}


# ---------------------------------------------------------------- 问题类型


QUESTION_TYPE_FACT = "fact"
QUESTION_TYPE_CONCEPT = "concept"
QUESTION_TYPE_PROBLEM_SOLVING = "problem_solving"
QUESTION_TYPE_HOMEWORK = "homework"
QUESTION_TYPE_TRANSLATION = "translation"
QUESTION_TYPE_WRITING = "writing"
QUESTION_TYPE_WRITING_REVIEW = "writing_review"
QUESTION_TYPE_MISTAKE_ANALYSIS = "mistake_analysis"
QUESTION_TYPE_REVIEW = "review"
QUESTION_TYPE_PRACTICE = "practice"
QUESTION_TYPE_CHAT = "chat"
QUESTION_TYPE_OTHER = "other"

QUESTION_TYPES: tuple[str, ...] = (
    QUESTION_TYPE_FACT,
    QUESTION_TYPE_CONCEPT,
    QUESTION_TYPE_PROBLEM_SOLVING,
    QUESTION_TYPE_HOMEWORK,
    QUESTION_TYPE_TRANSLATION,
    QUESTION_TYPE_WRITING,
    QUESTION_TYPE_WRITING_REVIEW,
    QUESTION_TYPE_MISTAKE_ANALYSIS,
    QUESTION_TYPE_REVIEW,
    QUESTION_TYPE_PRACTICE,
    QUESTION_TYPE_CHAT,
    QUESTION_TYPE_OTHER,
)

QUESTION_TYPE_LABELS: dict[str, str] = {
    QUESTION_TYPE_FACT: "事实问答",
    QUESTION_TYPE_CONCEPT: "概念解释",
    QUESTION_TYPE_PROBLEM_SOLVING: "引导解题",
    QUESTION_TYPE_HOMEWORK: "作业题",
    QUESTION_TYPE_TRANSLATION: "翻译释义",
    QUESTION_TYPE_WRITING: "写作",
    QUESTION_TYPE_WRITING_REVIEW: "作文修改",
    QUESTION_TYPE_MISTAKE_ANALYSIS: "错题分析",
    QUESTION_TYPE_REVIEW: "复习梳理",
    QUESTION_TYPE_PRACTICE: "练习出题",
    QUESTION_TYPE_CHAT: "闲聊",
    QUESTION_TYPE_OTHER: "其他",
}


# ---------------------------------------------------------------- 难度


DIFFICULTY_ELEMENTARY = "elementary"
DIFFICULTY_JUNIOR = "junior"
DIFFICULTY_SENIOR = "senior"
DIFFICULTY_UNKNOWN = "unknown"

DIFFICULTIES: tuple[str, ...] = (
    DIFFICULTY_ELEMENTARY,
    DIFFICULTY_JUNIOR,
    DIFFICULTY_SENIOR,
    DIFFICULTY_UNKNOWN,
)

DIFFICULTY_LABELS: dict[str, str] = {
    DIFFICULTY_ELEMENTARY: "小学",
    DIFFICULTY_JUNIOR: "初中",
    DIFFICULTY_SENIOR: "高中",
    DIFFICULTY_UNKNOWN: "未判断",
}


# ---------------------------------------------------------------- 策略推导


#: 这些类型「直接把最终答案给出去」会替学生把思考做完，属于需要引导的场景。
#:
#: 刻意**不含** `fact` / `concept` / `translation`（问事实与释义，直接回答不会
#: 剥夺思考）与 `practice`（出题本身就是让学生练）。这份判断属于产品策略，
#: 因此集中在这里，不允许各调用方自己解释。
GUIDANCE_TYPES: frozenset[str] = frozenset(
    {
        QUESTION_TYPE_PROBLEM_SOLVING,
        QUESTION_TYPE_HOMEWORK,
        QUESTION_TYPE_MISTAKE_ANALYSIS,
        QUESTION_TYPE_WRITING_REVIEW,
    }
)


def needs_guidance_for(question_type: str) -> bool:
    """由问题类型推导 `needs_guidance`。

    这是唯一的推导入口：规则、模型、兜底三条路径都走它，所以同一个类型
    不可能出现两种说法。
    """
    return question_type in GUIDANCE_TYPES


def subject_label(subject: str) -> str:
    """科目中文名；未知取值回落到"通用"，不抛异常（只用于展示）。"""
    return SUBJECT_LABELS.get(subject, SUBJECT_LABELS[SUBJECT_GENERAL])


def question_type_label(question_type: str) -> str:
    """问题类型中文名；未知取值回落到"其他"。"""
    return QUESTION_TYPE_LABELS.get(question_type, QUESTION_TYPE_LABELS[QUESTION_TYPE_OTHER])


def difficulty_label(difficulty: str) -> str:
    """难度中文名；未知取值回落到"未判断"。"""
    return DIFFICULTY_LABELS.get(difficulty, DIFFICULTY_LABELS[DIFFICULTY_UNKNOWN])


def is_subject(value: object) -> bool:
    return isinstance(value, str) and value in SUBJECTS


def is_question_type(value: object) -> bool:
    return isinstance(value, str) and value in QUESTION_TYPES


def is_difficulty(value: object) -> bool:
    return isinstance(value, str) and value in DIFFICULTIES
