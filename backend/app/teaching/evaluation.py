"""学生回答评估（V0.6.4）：学生这一句，答得怎么样。

它只做一件事——**分类**。不生成任何教学回复、不决定策略、不调整提示等级，
也不构建 Prompt：那些分别是同版本的状态机、V0.6.5 与 V0.6.6 的事。

判定顺序（"优先用规则、规则不能判断时才允许调模型"的落点）：

```text
规则命中     →  直接返回（确定性高、零延迟、可复现，且不占用模型）
规则未命中   →  可 Mock 的本地模型评估（严格 JSON + 强制枚举输出）
模型也判不出 →  返回 None，由调用方兜底
```

两条规则直接判定（spec 明确要求）
--------------------------------

- "不知道 / 不会 / 没懂 / 想不到"等 → `STUCK`；
- "告诉我答案 / 直接给答案"等 → `REQUEST_ANSWER`。

`REQUEST_ANSWER` 的规则**必须排在 `STUCK` 前面**：`这道题我不会，直接告诉我答案`
两边的词都命中，而学生的意图是要答案。

"具体步骤对不对"（`CORRECT` / `PARTIAL` / `INCORRECT` / `OFF_TOPIC`）不是关键词
能判的，所以规则表**刻意不收**任何"像是对的 / 像是错的"之类的词——判不出就交给
模型，而不是猜。

与 `TurnRelation` 的关系
------------------------

两者是**不同的轴**，互不替代：`TurnRelation`（`relation.py`）回答"这一轮与当前题
是什么关系"，`StudentResponseStatus` 回答"学生答得怎么样"。所以 `不知道` 在两个
模块里各自出现一次是**正常的**——它既可以是 `FOLLOW_UP`，也可以是 `STUCK`。
两个模块因此**不互相 import 关键词表**：各管一轴，各自演进。

返回值约定
----------

- 判得出 → `StudentResponseStatus` 成员（**包括**模型自己给出 `UNKNOWN`）；
- 判不出 → `None`（模型不可用 / 非 JSON / 枚举外取值）。兜底成什么由调用方决定，
  因为"没判出来"与"判出来是 `UNKNOWN`"不是一回事；
- 空回答 → 抛 `EmptyStudentResponseError`（那是调用方给错了输入）；
- `asyncio.CancelledError` 必须原样上抛。
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.core.logging import get_logger
from app.llm.base import LLMChatOptions, LLMClient
from app.llm.errors import LLMError
from app.teaching.errors import EmptyStudentResponseError
from app.teaching.relation import extract_json_object
from app.teaching.taxonomy import STUDENT_RESPONSE_STATUSES, StudentResponseStatus

__all__ = [
    "EVALUATION_SYSTEM_PROMPT",
    "STUDENT_RESPONSE_RULES",
    "HybridStudentResponseEvaluator",
    "ModelAssistedStudentResponseEvaluator",
    "RuleBasedStudentResponseEvaluator",
    "StudentResponseEvaluator",
    "build_evaluation_prompt",
    "build_student_response_evaluator",
]

logger = get_logger(__name__)

#: 评估只需要一个短 JSON；给太多 token 反而容易让模型在 JSON 前后加解释
EVALUATION_MAX_TOKENS = 64

#: 这是"照章办事"，不要发挥
EVALUATION_TEMPERATURE = 0.0


# ------------------------------------------------------------------ 规则表

#: 有序的学生回答规则：`(规则 id, 状态, 关键词…)`，靠前的优先。
#:
#: 顺序就是优先级：`REQUEST_ANSWER` 必须在 `STUCK` 前面（"我不会，直接告诉我答案"
#: 同时命中两边，学生的意图是要答案）。
#:
#: 为什么不把 `CORRECT` / `PARTIAL` / `INCORRECT` / `OFF_TOPIC` 也写成规则：
#: "这个步骤对不对"要求读懂题目与算式，关键词判不了。规则表只收**明确到不需要
#: 理解题目**的说法，其余交给模型——判不出就交给模型，而不是猜。
STUDENT_RESPONSE_RULES: tuple[
    tuple[str, StudentResponseStatus, tuple[str, ...]], ...
] = (
    (
        "r-response-request-answer",
        StudentResponseStatus.REQUEST_ANSWER,
        (
            "直接告诉我", "直接说吧", "直接说答案", "直接给答案", "直接给个答案",
            "直接写答案", "告诉我答案", "给我答案", "把答案给我", "我要答案",
            "说答案", "报答案", "答案是什么直接说",
            "别提示了直接说", "不用提示直接给答案",
        ),
    ),
    (
        "r-response-stuck",
        StudentResponseStatus.STUCK,
        (
            # 说不会 / 不知道（长说法在前，"不会做" 是 "不会" 的超串）
            "不知道啊", "我不知道", "不知道怎么做", "不知道",
            "还是不会", "不会做", "不太会", "做不来", "不会",
            # 说想不到 / 没思路
            "想不出来", "想不到", "想不出", "没有思路", "没思路",
            # 说没懂
            "没听懂", "听不懂", "没看明白", "没明白", "没懂", "看不懂",
            "不明白", "不理解", "搞不懂",
        ),
    ),
)


# ------------------------------------------------------------------ 接口


class StudentResponseEvaluator(ABC):
    """学生回答评估契约。

    实现必须可替换：调用方只依赖本接口，测试注入假实现即可，不需要真实模型。

    - `message`：学生这一轮的原始文本；
    - `question`：当前这道题的题面（可选）。判断"步骤对不对"需要它，判"卡住 /
      要答案"不需要——传 `None` 时实现也必须能工作。
    """

    #: 实现标识，用于日志
    name: str = "unknown"

    @abstractmethod
    async def evaluate(
        self,
        message: str,
        *,
        question: str | None = None,
    ) -> StudentResponseStatus | None:
        """判定学生这一轮回答的状态；判不出时返回 `None`。"""


# ------------------------------------------------------------------ 规则实现


class RuleBasedStudentResponseEvaluator(StudentResponseEvaluator):
    """基于关键词的规则评估（确定性、零延迟、不调模型）。"""

    name = "rules"

    def match(self, message: str) -> StudentResponseStatus | None:
        """规则能否明确判定。`None` 表示"该交给模型了"。"""
        text = message.strip()
        if not text:
            raise EmptyStudentResponseError("学生回答不能为空")

        for _rule_id, status, patterns in STUDENT_RESPONSE_RULES:
            for pattern in patterns:
                if pattern in text:
                    return status
        return None

    async def evaluate(
        self,
        message: str,
        *,
        question: str | None = None,
    ) -> StudentResponseStatus | None:
        return self.match(message)


# ------------------------------------------------------------------ 模型实现

EVALUATION_SYSTEM_PROMPT = f"""你是「AI 学习助手」的学生回答评估器。学生会做一道题，下面会给出题面与他这一次的回答。请判断这一次回答的状态，**只输出一个 JSON 对象**，不要输出解释、不要使用 Markdown 代码块。

字段与允许的取值（只能从中选，不得自造）：
- status: {", ".join(member.name for member in STUDENT_RESPONSE_STATUSES)}

含义：
- CORRECT：学生给出了正确的最终结果
- PARTIAL：学生给出的步骤部分正确，但还没有得到最终结果
- INCORRECT：学生的步骤或结果有明显错误
- STUCK：学生表示不会、不知道、没思路（没有给出具体步骤）
- REQUEST_ANSWER：学生直接要求你给出答案
- OFF_TOPIC：学生的回答与这道题无关
- UNKNOWN：无法判断属于上面哪一类

示例：
题目：3x+5=20，求 x。学生：x=5 → {{"status": "CORRECT"}}
题目：3x+5=20，求 x。学生：3x=15 → {{"status": "PARTIAL"}}
题目：3x+5=20，求 x。学生：x=3 → {{"status": "INCORRECT"}}
题目：3x+5=20，求 x。学生：不知道 → {{"status": "STUCK"}}
题目：3x+5=20，求 x。学生：直接告诉我答案 → {{"status": "REQUEST_ANSWER"}}
"""


def build_evaluation_prompt(message: str, question: str | None) -> str:
    """拼出发给评估模型的用户消息。

    有题面时把题面一起给出——判断"步骤对不对"离不开它；没有题面时只给出回答，
    此时模型仍能判 `STUCK` / `REQUEST_ANSWER` / `OFF_TOPIC`。
    """
    if question is not None and question.strip():
        return f"题目：{question.strip()}\n学生回答：{message}"
    return f"学生回答：{message}"


class ModelAssistedStudentResponseEvaluator(StudentResponseEvaluator):
    """规则拿不准时，用本地模型的严格结构化输出评估。

    三层保障与 V0.5 的分类器同构：约束解码（`response_format=json_object`）、
    只接受 JSON 对象本身、`status` 必须是词表里登记过的取值。

    任何一步失败都**不往上抛**，统一返回 `None`（"判不出"）。唯一的例外是
    空回答与 `asyncio.CancelledError`。
    """

    name = "model"

    def __init__(
        self,
        client: LLMClient,
        *,
        max_tokens: int = EVALUATION_MAX_TOKENS,
        temperature: float = EVALUATION_TEMPERATURE,
    ) -> None:
        self._client = client
        self._max_tokens = max_tokens
        self._temperature = temperature

    async def evaluate(
        self,
        message: str,
        *,
        question: str | None = None,
    ) -> StudentResponseStatus | None:
        text = message.strip()
        if not text:
            raise EmptyStudentResponseError("学生回答不能为空")

        try:
            reply = await self._client.chat(
                build_evaluation_prompt(text, question),
                options=LLMChatOptions(
                    system_prompt=EVALUATION_SYSTEM_PROMPT,
                    request_json=True,
                    temperature=self._temperature,
                    max_tokens=self._max_tokens,
                ),
            )
        except LLMError as exc:
            logger.warning(
                "学生回答评估调用模型失败 | code=%s | message_chars=%d",
                exc.code,
                len(text),
            )
            return None

        payload = extract_json_object(reply.reply)
        if payload is None:
            logger.warning("学生回答评估结果不是 JSON 对象 | message_chars=%d", len(text))
            return None

        raw = payload.get("status")
        if not isinstance(raw, str):
            logger.warning("学生回答评估缺少 status 字段 | message_chars=%d", len(text))
            return None
        try:
            return StudentResponseStatus[raw]
        except KeyError:
            logger.warning(
                "学生回答评估给出枚举外取值 | status=%s | message_chars=%d",
                raw,
                len(text),
            )
            return None


# ------------------------------------------------------------------ 组合实现


class HybridStudentResponseEvaluator(StudentResponseEvaluator):
    """规则优先、模型兜底。两个子实现都可替换（测试注入假实现）。"""

    name = "hybrid"

    def __init__(
        self,
        rules: StudentResponseEvaluator,
        model: StudentResponseEvaluator,
    ) -> None:
        self._rules = rules
        self._model = model

    async def evaluate(
        self,
        message: str,
        *,
        question: str | None = None,
    ) -> StudentResponseStatus | None:
        text = message.strip()
        if not text:
            raise EmptyStudentResponseError("学生回答不能为空")

        try:
            matched = await self._rules.evaluate(text, question=question)
        except EmptyStudentResponseError:
            raise
        except Exception:
            # 规则表出问题不该让整条链失效，记堆栈后继续走模型
            logger.exception("规则评估学生回答出现未预期错误，改走模型")
            matched = None

        if matched is not None:
            return matched

        try:
            return await self._model.evaluate(text, question=question)
        except EmptyStudentResponseError:
            raise
        except Exception:
            # 模型侧自带降级；兜到这一层说明降级本身出了问题
            logger.exception("模型评估学生回答出现未预期错误，判定为判不出")
            return None


def build_student_response_evaluator(client: LLMClient) -> StudentResponseEvaluator:
    """装配学生回答评估器。V0.6.4 只用本地模型（云端兜底属后续版本）。"""
    return HybridStudentResponseEvaluator(
        rules=RuleBasedStudentResponseEvaluator(),
        model=ModelAssistedStudentResponseEvaluator(client),
    )
