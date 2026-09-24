"""确定性教学策略选择器（V0.6.2）。

职责很窄：把 V0.5 的 `question_type` **确定性地**映射成 V0.6.1 的
`TeachingDecision`。这是"新题的第一刀"——`GUIDED_PROBLEM_SOLVING` 只给一个
初始的 L1 方向，之后要不要升级由 V0.6.4 的状态机负责。

本版本**不做**的事（重要）：

- 没有任何模型调用：映射就是下面那张 `QUESTION_TYPE_STRATEGY` 表，
  "让模型来挑策略"是明确禁止的；
- 不看 `question` 原文、不看历史：不处理连续对话（属 V0.6.3）；
- 不做 Hint 升级、不评估学生回答（属 V0.6.4）；
- 不生成 Prompt（属 V0.6.5）、不接入聊天路由（属 V0.6.6）。

为什么不 import 分类器
----------------------
`app/teaching/base.py` 已经定了调子：教学引擎与分类器之间**只靠数据契约耦合**，
不互相 import。所以本模块自带一张映射表（键就是 V0.5 的 `question_type` 取值），
两边是否对得上由**测试**守着
（`tests/test_teaching_selector.py` 里同时导入两边做一致性断言）——
和"分类器不改变回答策略"用的是同一种守卫方式。

为什么非法输入直接抛错、而不是兜底成某个策略
--------------------------------------------
映射表**覆盖了全部 12 个合法问题类型**，所以走到"查不到"只可能是上游坏了。
这时候静默退回一个策略，会把"分类出错"伪装成"教学策略出错"，排查成本高得多。
`None` 是唯一例外：`base.py` 明确允许"还没分类"，它按 spec 里
`other → GENERAL` 的同一出口走 `GENERAL`，且带独立的 `reason_code` 留痕。
"""

from __future__ import annotations

from typing import NamedTuple

from app.teaching.base import TeachingEngine
from app.teaching.errors import UnknownQuestionTypeError
from app.teaching.models import TeachingDecision, build_decision
from app.teaching.taxonomy import HintLevel, TeachingStrategy

# ------------------------------------------------------------ 问题类型 → 策略

#: 问题类型 → 教学策略。**V0.6.2 唯一的一张映射表。**
#:
#: 键是 V0.5 的 `question_type` 取值（`app.classifier.taxonomy.QUESTION_TYPES`），
#: 值与 spec 的"固定映射"逐行一一对应。改动这张表就是改动教学策略，
#: 属于有意识的决定，必须同时改测试。
QUESTION_TYPE_STRATEGY: dict[str, TeachingStrategy] = {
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


# ------------------------------------------------------- 策略 → 初始默认决策


class StrategyDefault(NamedTuple):
    """一个策略的初始默认决策（＝"新题第一刀"时的 `hint_level` 与答案权限）。"""

    #: 初始提示等级；`None` 表示该策略不带提示等级
    hint_level: HintLevel | None
    #: 是否允许给出最终答案
    allow_final_answer: bool


#: 每个策略的初始默认决策。
#:
#: 前三条是 spec **明确钉死**的：
#:
#: - `DIRECT` / `EXPLAIN`：「允许直接给出问题所需内容」，所以不带提示等级、
#:   允许给出最终答案（V0.6.6 的人工验收样例：苹果的英文是什么 → DIRECT，直接回答）；
#: - `GUIDED_PROBLEM_SOLVING`：「L1，禁止最终答案」。
#:
#: spec 只规定了这三条，其余 6 个策略由本版本补默认值。补法是**沿用项目里已有的
#: "需要引导"语义**（V0.5 的 `GUIDANCE_TYPES`：把最终答案直接给出去会替学生把
#: 思考做完的那些类型）：
#:
#: - 需要引导 → 初始 `L1_DIRECTION`、不给最终答案；
#: - 不需要引导 → 不带提示等级、允许直接给出内容。
#:
#: 于是 `MISTAKE_ANALYSIS` / `WRITING_REVIEW`（V0.5 判为需要引导）拿到 L1，
#: 而 `WRITING_COACH` / `REVIEW` / `PRACTICE` / `GENERAL` 拿到"可直接给内容"。
#: 两边的对齐由测试守着（`test_defaults_follow_the_projects_guidance_semantics`）——
#: 将来若要改其中任一行，那个测试会先失败，逼着做一次有意识的决定。
#:
#: 注意 `L4_CHECK_STEP` / `L6_FULL_SOLUTION` 都不在这里：L4 只用于检查学生主动给出的
#: 步骤，L6 是"连续卡住或明确要答案"之后才允许的（V0.6.4 的升级链 + V0.6.6 验收）。
STRATEGY_DEFAULTS: dict[TeachingStrategy, StrategyDefault] = {
    TeachingStrategy.DIRECT: StrategyDefault(None, True),
    TeachingStrategy.EXPLAIN: StrategyDefault(None, True),
    TeachingStrategy.GUIDED_PROBLEM_SOLVING: StrategyDefault(HintLevel.L1_DIRECTION, False),
    TeachingStrategy.MISTAKE_ANALYSIS: StrategyDefault(HintLevel.L1_DIRECTION, False),
    TeachingStrategy.WRITING_REVIEW: StrategyDefault(HintLevel.L1_DIRECTION, False),
    TeachingStrategy.WRITING_COACH: StrategyDefault(None, True),
    TeachingStrategy.REVIEW: StrategyDefault(None, True),
    TeachingStrategy.PRACTICE: StrategyDefault(None, True),
    TeachingStrategy.GENERAL: StrategyDefault(None, True),
}


# ------------------------------------------------------------------ 原因码

#: 问题类型没给（`None`：尚未分类或不需要分类）时的原因码
REASON_UNCLASSIFIED = "unclassified_question"
#: 正常映射的原因码前缀，完整取值形如 `question_type:problem_solving`
REASON_QUESTION_TYPE_PREFIX = "question_type:"

#: 默认的决策来源标识（只进错误详情，方便定位"是谁构造的"）
_DEFAULT_ORIGIN = "strategy_selector"


# ------------------------------------------------------------------ 选择器


def select_decision(question_type: str | None, *, origin: str = _DEFAULT_ORIGIN) -> TeachingDecision:
    """按问题类型产出一个确定性的教学决策。**纯函数**。

    - `question_type` 必须是 V0.5 的 12 个合法取值之一 → 按 `QUESTION_TYPE_STRATEGY`
      映射策略，再套 `STRATEGY_DEFAULTS` 得到初始决策；
    - `question_type=None` → `GENERAL`（"还没分类"与 spec 里 `other` 走同一出口），
      原因码为 `unclassified_question`，便于和真的被判成 `other` 区分开；
    - 其余（不认识的名字、空串、非字符串、布尔……）→ 抛
      `UnknownQuestionTypeError`。**不会**静默造一个新策略出来。

    同样入参永远得到同样的决策（`origin` 只影响错误详情，不影响决策本身）。
    """
    if question_type is None:
        return _decide_for(TeachingStrategy.GENERAL, REASON_UNCLASSIFIED, origin=origin)

    if not isinstance(question_type, str):
        raise UnknownQuestionTypeError(
            "question_type 必须是字符串或 None",
            details={
                "field": "question_type",
                "value": type(question_type).__name__,
                "allowed": sorted(QUESTION_TYPE_STRATEGY),
                "origin": origin,
            },
        )

    strategy = QUESTION_TYPE_STRATEGY.get(question_type)
    if strategy is None:
        raise UnknownQuestionTypeError(
            f"未知的问题类型：{question_type!r}",
            details={
                "field": "question_type",
                "value": question_type,
                "allowed": sorted(QUESTION_TYPE_STRATEGY),
                "origin": origin,
            },
        )

    return _decide_for(strategy, f"{REASON_QUESTION_TYPE_PREFIX}{question_type}", origin=origin)


def _decide_for(strategy: TeachingStrategy, reason_code: str, *, origin: str) -> TeachingDecision:
    """套用该策略的初始默认决策，并走唯一的契约构造入口。"""
    default = STRATEGY_DEFAULTS[strategy]
    return build_decision(
        strategy=strategy,
        hint_level=default.hint_level,
        allow_final_answer=default.allow_final_answer,
        reason_code=reason_code,
        origin=origin,
    )


class StrategySelector(TeachingEngine):
    """`TeachingEngine` 的第一个实现：确定性映射，不调用任何模型。

    可替换性：调用方只依赖 `TeachingEngine` 接口，测试可以注入别的实现；
    本类的行为是纯函数式的，同一个问题类型永远得到同一个决策。
    """

    name = "deterministic_strategy_selector"

    async def decide(
        self,
        question: str,
        *,
        question_type: str | None = None,
    ) -> TeachingDecision:
        """按 `question_type` 产出决策。

        V0.6.2 **不使用 `question` 原文**——本版本只按问题类型确定性映射，
        读原文是 V0.6.3（追问识别）及以后的事。参数保留是为了满足接口契约，
        调用方不必为此分两条路径。
        """
        return select_decision(question_type, origin=type(self).__name__)


__all__ = [
    "QUESTION_TYPE_STRATEGY",
    "REASON_QUESTION_TYPE_PREFIX",
    "REASON_UNCLASSIFIED",
    "STRATEGY_DEFAULTS",
    "StrategyDefault",
    "StrategySelector",
    "select_decision",
]
