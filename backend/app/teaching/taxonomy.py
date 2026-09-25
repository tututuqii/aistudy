"""教学引擎的固定词表（V0.6.1 起，V0.6.3 / V0.6.4 扩充）。

这是全仓库**唯一**定义这几套取值的地方：

- `TeachingStrategy`（9 个教学策略）与 `HintLevel`（L0～L6）——V0.6.1；
- `TeachingStateStatus`（4 个教学状态）与 `TurnRelation`（3 种回合关系）——V0.6.3；
- `StudentResponseStatus`（7 种学生回答状态）——V0.6.4；
- `TeachingStrictness`（3 档教学严格程度）——V1.0。

V0.6.2 的策略选择器、V0.6.3 的教学状态、V0.6.4 的评估器与状态机、V0.6.5 的
Prompt Compiler、V0.6.6 的消息元数据都从这里取值。加策略、改提示等级、调状态名，
都只改这一个文件。

本文件里唯一的"规则"是**合法性判定**（`ALLOWED_HINT_LEVELS`）：它回答
"这个策略允许携带哪些提示等级"，**不**回答"这道题该用哪个策略"。后者是教学
策略决策，属于 V0.6.2 及以后，本版本刻意不做（见 `app/teaching/__init__.py`）。
"""

from __future__ import annotations

from enum import Enum

# ---------------------------------------------------------------- 教学策略


class TeachingStrategy(Enum):
    """教学策略（固定枚举，9 个）。

    **成员名就是对外的规范字符串**（`TeachingDecision.to_dict()` 输出的就是它），
    所以 `TeachingStrategy["DIRECT"]` 与 `TeachingStrategy("DIRECT")` 都能取到成员，
    而 `TeachingStrategy["BOGUS"]` / `TeachingStrategy("BOGUS")` 一律失败——
    "枚举不能接受任意字符串"由枚举本身保证，不靠调用方自觉。
    """

    #: 直接给出问题所需内容：事实问答、翻译释义
    DIRECT = "DIRECT"
    #: 解释概念：先核心，再给适龄例子
    EXPLAIN = "EXPLAIN"
    #: 引导解题：给方向与台阶，不替学生把题做完
    GUIDED_PROBLEM_SOLVING = "GUIDED_PROBLEM_SOLVING"
    #: 写作辅导
    WRITING_COACH = "WRITING_COACH"
    #: 作文批改
    WRITING_REVIEW = "WRITING_REVIEW"
    #: 错题分析
    MISTAKE_ANALYSIS = "MISTAKE_ANALYSIS"
    #: 复习梳理
    REVIEW = "REVIEW"
    #: 练习出题
    PRACTICE = "PRACTICE"
    #: 通用：闲聊与其他
    GENERAL = "GENERAL"


#: 全部策略，顺序即 `TeachingStrategy` 的定义顺序
STRATEGIES: tuple[TeachingStrategy, ...] = tuple(TeachingStrategy)

STRATEGY_LABELS: dict[TeachingStrategy, str] = {
    TeachingStrategy.DIRECT: "直接回答",
    TeachingStrategy.EXPLAIN: "概念解释",
    TeachingStrategy.GUIDED_PROBLEM_SOLVING: "引导解题",
    TeachingStrategy.WRITING_COACH: "写作辅导",
    TeachingStrategy.WRITING_REVIEW: "作文批改",
    TeachingStrategy.MISTAKE_ANALYSIS: "错题分析",
    TeachingStrategy.REVIEW: "复习梳理",
    TeachingStrategy.PRACTICE: "练习出题",
    TeachingStrategy.GENERAL: "通用",
}


# ---------------------------------------------------------------- 提示等级


#: 提示等级的取值下限
MIN_HINT_LEVEL = 0
#: 提示等级的取值上限
MAX_HINT_LEVEL = 6


class HintLevel(Enum):
    """提示等级 L0～L6（固定枚举，数值只能是 0～6）。

    成员值就是等级号，所以"只能是 0～6"是**构造性**保证：
    `HintLevel(7)` / `HintLevel(-1)` 直接抛 `ValueError`。

    括号里是各等级在 V0.6.5 里被翻译成的行为（写在这里是为了让词表和语义
    放在同一处；本文件不实现这些行为）。
    """

    #: L0 澄清：学生的问题本身不清楚，先问清楚
    L0_CLARIFY = 0
    #: L1 方向：只给一个方向，不给答案与完整步骤
    L1_DIRECTION = 1
    #: L2 知识：提醒需要的知识、公式或规则，不给关键结果
    L2_KNOWLEDGE = 2
    #: L3 第一步：说明第一步及其原因，然后停下
    L3_FIRST_STEP = 3
    #: L4 检查步骤：检查学生主动给出的步骤（不属于普通升级链）
    L4_CHECK_STEP = 4
    #: L5 详细引导：详细拆解，最后关键步骤仍尽量留给学生
    L5_DETAILED_GUIDANCE = 5
    #: L6 完整讲解：允许完整过程与最终答案
    L6_FULL_SOLUTION = 6

    @property
    def level(self) -> int:
        """等级号（0～6），等价于 `value`。"""
        return self.value

    @classmethod
    def from_level(cls, level: object) -> "HintLevel":
        """按等级号取成员；越界、非整数、布尔一律拒绝。

        布尔必须单独挡掉：`isinstance(True, int)` 在 Python 里为真，
        不挡的话 `from_level(True)` 会静默变成 `L1`。
        """
        if isinstance(level, bool) or not isinstance(level, int):
            raise ValueError(
                f"提示等级必须是 {MIN_HINT_LEVEL}～{MAX_HINT_LEVEL} 之间的整数，"
                f"收到 {level!r}"
            )
        if not MIN_HINT_LEVEL <= level <= MAX_HINT_LEVEL:
            raise ValueError(
                f"提示等级只能是 {MIN_HINT_LEVEL}～{MAX_HINT_LEVEL}，收到 {level!r}"
            )
        return cls(level)


#: 全部提示等级，顺序即定义顺序（L0 → L6）
HINT_LEVELS: tuple[HintLevel, ...] = tuple(HintLevel)

HINT_LEVEL_LABELS: dict[HintLevel, str] = {
    HintLevel.L0_CLARIFY: "澄清问题",
    HintLevel.L1_DIRECTION: "方向提示",
    HintLevel.L2_KNOWLEDGE: "知识提示",
    HintLevel.L3_FIRST_STEP: "第一步提示",
    HintLevel.L4_CHECK_STEP: "步骤检查",
    HintLevel.L5_DETAILED_GUIDANCE: "详细引导",
    HintLevel.L6_FULL_SOLUTION: "完整讲解",
}


# ------------------------------------------------- 策略 × 提示等级：合法性表


_ALL_HINT_LEVELS: frozenset[HintLevel] = frozenset(HINT_LEVELS)
_NO_HINT_LEVELS: frozenset[HintLevel] = frozenset()

#: 每个策略允许携带的提示等级。**这是合法性判定的唯一来源。**
#:
#: 只把 V0.6.2 的默认决策与 V0.6.6 的人工验收已经钉死的两项收紧：
#:
#: - `DIRECT` / `EXPLAIN`：「允许直接给出问题所需内容」，验收样例是
#:   「苹果的英文是什么 → DIRECT，直接回答」——这两个策略就是"直接给内容"，
#:   不该再挂一个提示等级，所以只允许 `None`。
#: - 其余策略一律**开放 L0～L6**。
#:
#: 为什么其余不一起收紧：各策略的提示语义要由 V0.6.4 的状态机与 V0.6.5 的
#: Compiler 定义。V0.6.1 提前替它们收紧，就是"在没有依据的情况下做策略决定"，
#: 而且一旦猜错就会挡住后续版本（契约版本的价值在于能被后续版本长期沿用）。
ALLOWED_HINT_LEVELS: dict[TeachingStrategy, frozenset[HintLevel]] = {
    TeachingStrategy.DIRECT: _NO_HINT_LEVELS,
    TeachingStrategy.EXPLAIN: _NO_HINT_LEVELS,
    TeachingStrategy.GUIDED_PROBLEM_SOLVING: _ALL_HINT_LEVELS,
    TeachingStrategy.WRITING_COACH: _ALL_HINT_LEVELS,
    TeachingStrategy.WRITING_REVIEW: _ALL_HINT_LEVELS,
    TeachingStrategy.MISTAKE_ANALYSIS: _ALL_HINT_LEVELS,
    TeachingStrategy.REVIEW: _ALL_HINT_LEVELS,
    TeachingStrategy.PRACTICE: _ALL_HINT_LEVELS,
    TeachingStrategy.GENERAL: _ALL_HINT_LEVELS,
}


# ---------------------------------------------------------------- 教学状态


class TeachingStateStatus(Enum):
    """教学状态（固定枚举，4 个；V0.6.3）。

    - `ACTIVE`：正在教这一道题——一名 Session **最多一个**（数据库上有部分
      唯一索引守着）；
    - `SOLVED`：这道题做完了。"到底做没做完"由 V0.6.4 的评估判定，
      本版本不会自己进这个状态；
    - `ABANDONED`：这道题被放弃了（学生开了新题，或主动重置）；
    - `IDLE`：空闲，没有正在进行的题——reset 的落点。

    成员名就是对外的规范字符串：落库、进接口用的都是它。
    """

    IDLE = "IDLE"
    ACTIVE = "ACTIVE"
    SOLVED = "SOLVED"
    ABANDONED = "ABANDONED"


#: 全部教学状态，顺序即定义顺序
TEACHING_STATUSES: tuple[TeachingStateStatus, ...] = tuple(TeachingStateStatus)

TEACHING_STATUS_LABELS: dict[TeachingStateStatus, str] = {
    TeachingStateStatus.IDLE: "空闲",
    TeachingStateStatus.ACTIVE: "进行中",
    TeachingStateStatus.SOLVED: "已完成",
    TeachingStateStatus.ABANDONED: "已放弃",
}

#: 结束了、没有活动题的状态。`ACTIVE` **不在**其中——它是唯一"正在进行"的状态，
#: 也是"一名 Session 最多一个"约束里被约束的那个值。
INACTIVE_TEACHING_STATUSES: frozenset[TeachingStateStatus] = frozenset(
    {
        TeachingStateStatus.IDLE,
        TeachingStateStatus.SOLVED,
        TeachingStateStatus.ABANDONED,
    }
)


# ---------------------------------------------------------------- 回合关系


class TurnRelation(Enum):
    """这一轮消息与当前题目的关系（固定枚举，3 个；V0.6.3）。

    - `NEW_QUESTION`：开启了新的一道题。**当前没有活动教学状态时，任何消息
      都是新题**——没有"上一题"就谈不上追问；
    - `FOLLOW_UP`：对当前这道题的追问（"不知道" / "还是不会" / "然后呢"）；
    - `CONTROL`：对教学流程的控制意图（"直接告诉我" / "换一题" / "结束"）。

    它**只**回答"这条消息属于哪一种"，不判断学生答得对不对、也不决定 Hint
    要不要升级——前者是 V0.6.4 的 `StudentResponseEvaluator`，后者是同一版本
    的 `TeachingStateMachine`。
    """

    FOLLOW_UP = "FOLLOW_UP"
    NEW_QUESTION = "NEW_QUESTION"
    CONTROL = "CONTROL"


#: 全部回合关系，顺序即定义顺序
TURN_RELATIONS: tuple[TurnRelation, ...] = tuple(TurnRelation)

TURN_RELATION_LABELS: dict[TurnRelation, str] = {
    TurnRelation.FOLLOW_UP: "追问",
    TurnRelation.NEW_QUESTION: "新题",
    TurnRelation.CONTROL: "控制意图",
}


# ---------------------------------------------------------------- 学生回答评估


class StudentResponseStatus(Enum):
    """学生这一次回答的状态（固定枚举，7 个；V0.6.4）。

    它回答的是"学生答得怎么样"，**不是**"这一轮是什么关系"——后者是
    `TurnRelation`。同一句话可以既被判成追问、又被判成卡住（"我还是不会"），
    两个判断互不替代，各自服务不同的决策。

    - `CORRECT`：给出了正确的**最终结果**。七个取值里只有它会让题目进入
      `SOLVED`；
    - `PARTIAL`：步骤部分正确，但还没得到最终结果——**不得**当成整题做完；
    - `INCORRECT`：步骤或结果有明显错误；
    - `STUCK`：说不会、不知道、没思路（"不知道/不会/没懂/想不到"由规则直接判定）；
    - `REQUEST_ANSWER`：直接要求给出答案（"告诉我答案/直接给答案"由规则直接判定）；
    - `OFF_TOPIC`：回答与这道题无关；
    - `UNKNOWN`：看了也判不出属于上面哪一类。

    成员名就是对外的规范字符串——它会被写进 `TeachingState.last_evaluation`。
    """

    CORRECT = "CORRECT"
    PARTIAL = "PARTIAL"
    INCORRECT = "INCORRECT"
    STUCK = "STUCK"
    REQUEST_ANSWER = "REQUEST_ANSWER"
    OFF_TOPIC = "OFF_TOPIC"
    UNKNOWN = "UNKNOWN"


#: 全部学生回答状态，顺序即定义顺序
STUDENT_RESPONSE_STATUSES: tuple[StudentResponseStatus, ...] = tuple(StudentResponseStatus)

STUDENT_RESPONSE_LABELS: dict[StudentResponseStatus, str] = {
    StudentResponseStatus.CORRECT: "回答正确",
    StudentResponseStatus.PARTIAL: "部分正确",
    StudentResponseStatus.INCORRECT: "有错误",
    StudentResponseStatus.STUCK: "卡住了",
    StudentResponseStatus.REQUEST_ANSWER: "直接要答案",
    StudentResponseStatus.OFF_TOPIC: "与题无关",
    StudentResponseStatus.UNKNOWN: "无法判断",
}

#: **算作"尝试过但没得出正确最终结果"**的状态：它们让 `failed_attempts` 加一。
#:
#: `STUCK` 与 `REQUEST_ANSWER` 都**不**在其中，这是有意的：`failed_attempts`
#: 是"学生真的动手做了几次"的证据，而 V0.6.4 的 REQUEST_ANSWER 门槛
#: （`failed_attempts >= 2` 才允许进入 L6）正是用来挡"过早要答案"的。
#: 若把 `STUCK` 也计进去，学生只要连说两次"不会"再去要答案就能绕过这道保护。
FAILED_ATTEMPT_STATUSES: frozenset[StudentResponseStatus] = frozenset(
    {
        StudentResponseStatus.PARTIAL,
        StudentResponseStatus.INCORRECT,
    }
)

#: 教学严格程度（V1.0）：家长在配置页面唯一能调节的"教的松紧"。
#:
#: 它**只**调节 Hint 升级的节奏（学生要卡住几次、一次升几级），
#: 不替换 Teaching Engine：策略选择、Prompt 编译、教学状态、
#: `failed_attempts` 的 L6 门槛都跟它无关。
#:
#: `STANDARD` 与 V0.6.4 起冻结的行为**逐格相同**（1 次卡住升 1 级），
#: 所以"没配置过的家庭"看到的教法与 V0.9 一字不差。
class TeachingStrictness(Enum):
    """教学严格程度（固定枚举，3 个；V1.0）。

    成员名就是对外的规范字符串——配置项在数据库与接口里都用它。
    """

    LENIENT = "LENIENT"
    STANDARD = "STANDARD"
    STRICT = "STRICT"


#: 全部严格程度，顺序即定义顺序（宽松 → 严格）
TEACHING_STRICTNESS_LEVELS: tuple[TeachingStrictness, ...] = tuple(TeachingStrictness)

TEACHING_STRICTNESS_LABELS: dict[TeachingStrictness, str] = {
    TeachingStrictness.LENIENT: "宽松",
    TeachingStrictness.STANDARD: "标准",
    TeachingStrictness.STRICT: "严格",
}

#: 未配置时的默认值。**刻意**是"与既有行为完全相同"的那一档：
#: 新版本上线不该悄悄改变所有家庭原本的教法节奏。
DEFAULT_TEACHING_STRICTNESS = TeachingStrictness.STANDARD


def strictness_label(strictness: TeachingStrictness) -> str:
    """严格程度的中文名（只用于展示，不进契约）。"""
    return TEACHING_STRICTNESS_LABELS[strictness]


def is_teaching_strictness(value: object) -> bool:
    return isinstance(value, TeachingStrictness)


# ---------------------------------------------------------------- 取值助手


def strategy_label(strategy: TeachingStrategy) -> str:
    """策略的中文名。入参必须是枚举成员（构造时已校验），故不做回落。"""
    return STRATEGY_LABELS[strategy]


def hint_level_label(hint_level: HintLevel | None) -> str | None:
    """提示等级的中文名；`None` 原样返回 `None`（"不携带提示等级"）。"""
    if hint_level is None:
        return None
    return HINT_LEVEL_LABELS[hint_level]


def hint_levels_allowed_for(strategy: TeachingStrategy) -> frozenset[HintLevel]:
    """该策略允许携带的提示等级集合（空集合＝只能为空）。"""
    return ALLOWED_HINT_LEVELS[strategy]


def is_hint_level_allowed(strategy: TeachingStrategy, hint_level: HintLevel | None) -> bool:
    """判断这个组合是否合法。

    `hint_level=None` 对**任何**策略都合法——契约明确允许提示等级为空。
    """
    if hint_level is None:
        return True
    return hint_level in ALLOWED_HINT_LEVELS[strategy]


def is_teaching_strategy(value: object) -> bool:
    return isinstance(value, TeachingStrategy)


def is_hint_level(value: object) -> bool:
    return isinstance(value, HintLevel)


def is_teaching_state_status(value: object) -> bool:
    return isinstance(value, TeachingStateStatus)


def is_turn_relation(value: object) -> bool:
    return isinstance(value, TurnRelation)


def teaching_status_label(status: TeachingStateStatus) -> str:
    """教学状态的中文名。入参必须是枚举成员，故不做回落。"""
    return TEACHING_STATUS_LABELS[status]


def turn_relation_label(relation: TurnRelation) -> str:
    """回合关系的中文名。入参必须是枚举成员，故不做回落。"""
    return TURN_RELATION_LABELS[relation]


def is_student_response_status(value: object) -> bool:
    return isinstance(value, StudentResponseStatus)


def student_response_label(status: StudentResponseStatus) -> str:
    """学生回答状态的中文名。入参必须是枚举成员，故不做回落。"""
    return STUDENT_RESPONSE_LABELS[status]


__all__ = [
    "ALLOWED_HINT_LEVELS",
    "DEFAULT_TEACHING_STRICTNESS",
    "FAILED_ATTEMPT_STATUSES",
    "HINT_LEVELS",
    "HINT_LEVEL_LABELS",
    "INACTIVE_TEACHING_STATUSES",
    "MAX_HINT_LEVEL",
    "MIN_HINT_LEVEL",
    "STRATEGIES",
    "STRATEGY_LABELS",
    "STUDENT_RESPONSE_LABELS",
    "STUDENT_RESPONSE_STATUSES",
    "TEACHING_STATUSES",
    "TEACHING_STATUS_LABELS",
    "TEACHING_STRICTNESS_LABELS",
    "TEACHING_STRICTNESS_LEVELS",
    "TURN_RELATIONS",
    "TURN_RELATION_LABELS",
    "HintLevel",
    "StudentResponseStatus",
    "TeachingStateStatus",
    "TeachingStrategy",
    "TeachingStrictness",
    "TurnRelation",
    "hint_level_label",
    "hint_levels_allowed_for",
    "is_hint_level",
    "is_hint_level_allowed",
    "is_student_response_status",
    "is_teaching_state_status",
    "is_teaching_strategy",
    "is_teaching_strictness",
    "is_turn_relation",
    "strategy_label",
    "strictness_label",
    "student_response_label",
    "teaching_status_label",
    "turn_relation_label",
]
