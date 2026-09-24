"""回合关系识别（V0.6.3）：这条消息是新题、追问，还是控制意图。

判定顺序（这就是 V0.6.3「优先用规则、规则不能判断时才允许调模型」的落点）：

```text
规则命中  →  直接返回（确定性高、零延迟、可复现，且不占用模型）
规则未命中 →  可 Mock 的本地模型判定（严格 JSON + 枚举校验）
模型也判不出 → 返回 None，由调用方兜底
```

两条设计上的取舍
----------------

**一、规则只收"明确的说法"，不收可能属于任何一类的词。**
`不会` / `没懂` / `然后呢` 是追问的典型说法；`直接告诉我` / `换一题` / `结束`
是控制意图的典型说法。像 `为什么` 这种词横跨新题与追问两边，一律不收——
判不出就交给模型，而不是猜。

**二、控制意图的规则排在追问前面。**
「这道题我不会，换一道」同时命中两边，学生的意图是换题（控制），
所以 CONTROL 必须先判。

本模块**不评估学生答得对不对**、**不升级 Hint**、**不构建 Prompt**：
前者属 V0.6.4，后者属 V0.6.4 / V0.6.5。
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from typing import Any

from app.core.logging import get_logger
from app.llm.base import LLMChatOptions, LLMClient
from app.llm.errors import LLMError
from app.teaching.errors import EmptyTurnMessageError
from app.teaching.taxonomy import TURN_RELATIONS, TurnRelation

__all__ = [
    "RELATION_SYSTEM_PROMPT",
    "TURN_RELATION_RULES",
    "HybridTurnRelationClassifier",
    "ModelAssistedTurnRelationClassifier",
    "RuleBasedTurnRelationClassifier",
    "TurnRelationClassifier",
    "build_turn_relation_classifier",
    "extract_json_object",
]

logger = get_logger(__name__)

#: 判定只需要一个短 JSON；给太多 token 反而容易让模型在 JSON 前后加解释
RELATION_MAX_TOKENS = 64

#: 这是"照章办事"，不要发挥
RELATION_TEMPERATURE = 0.0


# ------------------------------------------------------------------ 规则表

#: 有序的回合关系规则：`(规则 id, 关系, 关键词…)`，靠前的优先。
#:
#: 顺序就是优先级，改动前先想清楚"哪条更 specific"：
#: - 控制意图必须在追问前面：「这道题我不会，换一道」同时命中两边，
#:   而学生的意图是换题；
#: - 长说法要排在短说法前面：`不知道` 是 `不知道啊` 的子串，
#:   把长说法放前面，命中记录里留下的才是更具体的那个。
#:
#: 刻意**不收**过于宽泛的词：`为什么` / `怎么` / `再` 横跨新题与追问两边，
#: 收了会把「为什么天空是蓝色的」这种新题误判成追问。判不出就交给模型。
TURN_RELATION_RULES: tuple[tuple[str, TurnRelation, tuple[str, ...]], ...] = (
    (
        "r-turn-control",
        TurnRelation.CONTROL,
        (
            # 要答案
            "直接告诉我", "直接说吧", "直接说答案", "直接给答案",
            "直接给个答案", "告诉我答案", "给我答案", "把答案给我",
            "我要答案", "说答案", "报答案", "答案是什么直接说",
            "别提示", "不要提示", "不用提示", "别引导", "不要引导", "别问了",
            # 换题
            "新题", "换一题", "换个题", "换一道", "换题", "下一题",
            "换新题", "另外一道", "换一个题", "重新出一道",
            # 结束
            "结束了", "结束吧", "不学了", "不问了", "不聊了", "退出",
            "算了", "不用了", "就到这里", "停一下", "停止", "到此为止",
        ),
    ),
    (
        "r-turn-follow-up",
        TurnRelation.FOLLOW_UP,
        (
            # 说不会 / 不知道
            "不知道啊", "我不知道", "不知道",
            "还是不会", "不会做", "不太会", "我做不来", "不会",
            # 说没懂
            "没听懂", "听不懂", "没看明白", "没明白", "没懂",
            "看不懂", "不明白", "不理解",
            # 催下一步
            "然后怎么做", "接下来呢", "下一步呢", "之后呢", "接着呢", "然后呢",
            # 说卡住
            "卡住了", "卡住", "想不到", "想不出来", "没思路", "没有思路",
            # 要更多
            "再讲", "再说一遍", "详细点", "详细一点", "细一点", "讲慢点",
            # 说还是不行
            "还是不对", "还是不行", "不对啊", "不对吧",
        ),
    ),
)

# ------------------------------------------------------------------ 接口


class TurnRelationClassifier(ABC):
    """回合关系判定契约。

    实现必须可替换：调用方只依赖本接口，测试注入假实现即可，不需要真实模型。

    返回值约定：

    - 判得出 → `TurnRelation` 成员；
    - **判不出 → `None`**（而不是硬猜一个）。兜底成什么由调用方决定，
      因为那取决于"当前有没有正在进行的题"这层上下文，分类器看不到；
    - 空消息（`strip()` 后为空）→ 抛 `EmptyTurnMessageError`：那不是
      "判不出关系"，而是调用方给错了输入；
    - `asyncio.CancelledError` 必须原样上抛。
    """

    #: 实现标识，用于日志
    name: str = "unknown"

    @abstractmethod
    async def classify(self, message: str) -> TurnRelation | None:
        """判定这条消息与当前题目的关系；判不出时返回 `None`。"""


# ------------------------------------------------------------------ 规则实现


class RuleBasedTurnRelationClassifier(TurnRelationClassifier):
    """基于关键词的规则判定（确定性、零延迟、不调模型）。"""

    name = "rules"

    def match(self, message: str) -> TurnRelation | None:
        """规则能否明确判定。`None` 表示"该交给模型了"。"""
        text = message.strip()
        if not text:
            raise EmptyTurnMessageError("这一轮消息不能为空")

        for _rule_id, relation, patterns in TURN_RELATION_RULES:
            for pattern in patterns:
                if pattern in text:
                    return relation
        return None

    async def classify(self, message: str) -> TurnRelation | None:
        return self.match(message)


# ------------------------------------------------------------------ 模型实现

RELATION_SYSTEM_PROMPT = f"""你是「AI 学习助手」的对话关系判定器。学生正在跟着你做一道题，现在他说了下一句话。判断这句话与当前这道题的关系，**只输出一个 JSON 对象**，不要输出解释、不要使用 Markdown 代码块。

字段与允许的取值（只能从中选，不得自造）：
- relation: {", ".join(member.name for member in TURN_RELATIONS)}

含义：
- FOLLOW_UP：还在说同一道题（说不会、没懂、让你再讲一遍、问下一步）
- NEW_QUESTION：换成了一道新题（问别的知识点或别的问题）
- CONTROL：对流程下指令（要你直接给答案、要换题、要结束）

示例：
学生说：不知道 → {{"relation": "FOLLOW_UP"}}
学生说：还是没懂 → {{"relation": "FOLLOW_UP"}}
学生说：直接告诉我答案 → {{"relation": "CONTROL"}}
学生说：换一道题 → {{"relation": "CONTROL"}}
学生说：什么是质数 → {{"relation": "NEW_QUESTION"}}
"""

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def extract_json_object(text: str) -> Any:
    """从模型回复里取出 JSON 对象；取不到时返回 `None`。

    容忍 Markdown 代码块围栏与前后噪声（本地模型偶尔会加"好的："之类的前缀），
    但绝不"尽力解释"出一个结果——判不出就返回 `None`，由调用方兜底。
    """
    stripped = text.strip()
    if not stripped:
        return None

    candidates: list[str] = []
    fenced = _CODE_FENCE_RE.search(stripped)
    if fenced:
        candidates.append(fenced.group(1).strip())

    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end > start:
        candidates.append(stripped[start : end + 1])

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


class ModelAssistedTurnRelationClassifier(TurnRelationClassifier):
    """规则拿不准时，用本地模型的严格结构化输出判定。

    三层保障与 V0.5 的分类器同构：约束解码（`response_format=json_object`）、
    只接受 JSON 对象本身、`relation` 必须是词表里登记过的取值。

    任何一步失败都**不往上抛**，统一返回 `None`（"判不出"）。唯一的例外是
    空消息与 `asyncio.CancelledError`。
    """

    name = "model"

    def __init__(
        self,
        client: LLMClient,
        *,
        max_tokens: int = RELATION_MAX_TOKENS,
        temperature: float = RELATION_TEMPERATURE,
    ) -> None:
        self._client = client
        self._max_tokens = max_tokens
        self._temperature = temperature

    async def classify(self, message: str) -> TurnRelation | None:
        text = message.strip()
        if not text:
            raise EmptyTurnMessageError("这一轮消息不能为空")

        try:
            reply = await self._client.chat(
                f"学生说：{text}",
                options=LLMChatOptions(
                    system_prompt=RELATION_SYSTEM_PROMPT,
                    request_json=True,
                    temperature=self._temperature,
                    max_tokens=self._max_tokens,
                ),
            )
        except LLMError as exc:
            logger.warning(
                "回合关系判定调用模型失败 | code=%s | message_chars=%d",
                exc.code,
                len(text),
            )
            return None

        payload = extract_json_object(reply.reply)
        if payload is None:
            logger.warning("回合关系判定结果不是 JSON 对象 | message_chars=%d", len(text))
            return None

        raw = payload.get("relation")
        if not isinstance(raw, str):
            logger.warning("回合关系判定缺少 relation 字段 | message_chars=%d", len(text))
            return None
        try:
            return TurnRelation[raw]
        except KeyError:
            logger.warning(
                "回合关系判定给出枚举外取值 | relation=%s | message_chars=%d",
                raw,
                len(text),
            )
            return None


# ------------------------------------------------------------------ 组合实现


class HybridTurnRelationClassifier(TurnRelationClassifier):
    """规则优先、模型兜底。两个子实现都可替换（测试注入假实现）。"""

    name = "hybrid"

    def __init__(
        self,
        rules: TurnRelationClassifier,
        model: TurnRelationClassifier,
    ) -> None:
        self._rules = rules
        self._model = model

    async def classify(self, message: str) -> TurnRelation | None:
        text = message.strip()
        if not text:
            raise EmptyTurnMessageError("这一轮消息不能为空")

        try:
            matched = await self._rules.classify(text)
        except EmptyTurnMessageError:
            raise
        except Exception:
            # 规则表出问题不该让整条链失效，记堆栈后继续走模型
            logger.exception("规则判定回合关系出现未预期错误，改走模型")
            matched = None

        if matched is not None:
            return matched

        try:
            return await self._model.classify(text)
        except EmptyTurnMessageError:
            raise
        except Exception:
            # 模型侧自带降级；兜到这一层说明降级本身出了问题
            logger.exception("模型判定回合关系出现未预期错误，判定为判不出")
            return None


def build_turn_relation_classifier(client: LLMClient) -> TurnRelationClassifier:
    """装配回合关系判定器。V0.6.3 只用本地模型（云端兜底属后续版本）。"""
    return HybridTurnRelationClassifier(
        rules=RuleBasedTurnRelationClassifier(),
        model=ModelAssistedTurnRelationClassifier(client),
    )
