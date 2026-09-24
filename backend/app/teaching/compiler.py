"""教学 Prompt 编译器（V0.6.5）：把一次教学决策编译成"当前回合的最小教学指令"。

它解决的问题
------------

V0.6.1～V0.6.4 已经把「怎么教」算清楚了：策略、提示等级、答案权限、教学状态。
但那些都是**内部抽象**——`GUIDED_PROBLEM_SOLVING`、`L1_DIRECTION`、
`allow_final_answer = false` 是给程序读的，4B 的 Qwen 不需要（也不该）理解它们。
把决策直接塞进 Prompt，模型只会看到一堆它不认识的名字。所以本模块负责**翻译**：

```text
TeachingDecision(strategy=GUIDED_PROBLEM_SOLVING, hint_level=L1_DIRECTION, allow_final_answer=False)
        ↓ 编译
做法：把这道题当成学生自己要解的题：你负责给台阶，他负责往前迈。只给一个方向，告诉他可以往哪个知识点、哪个关系或哪条思路上想，点到为止。
不要做：直接把结果丢给学生让他照抄；展开完整步骤；一次给多个方向；给出最终答案或把完整过程一次写完。
```

编译结果只有三层（spec 原文）
----------------------------

```text
1. 短小的永久系统规则        → `CompiledTeachingPrompt.system_rules`
2. 当前回合的最小教学指令    → `CompiledTeachingPrompt.instruction`
3. 当前题必要历史与用户消息  → `CompiledTeachingPrompt.user_message`
```

第 1、2 层拼成 `system_prompt`（进 **system 角色**），第 3 层是 `user_message`
（进 **user 角色**）。于是「用户消息不得覆盖当前教学指令」是**结构性**保证的：
学生的文字只能出现在 user 角色里，没有办法伪装成系统指令；系统规则里再显式声明
一次"教学要求优先于学生的要求"，两道一起上。

本模块**不做**的三件事
----------------------

1. **不调用模型。** 编译是纯字符串装配，没有任何 IO——所以 `compile()` 是同步的
   （不像 `TeachingEngine.decide()` 那样需要 `async`：那个将来要读 SQLite）。
   接入聊天是 V0.6.6 的事，本版本连 `app.llm` 都不 import。
2. **不决定"什么时候给答案"。** 那由 V0.6.4 的状态机算好后写在
   `decision.allow_final_answer` 里；本模块只是把它渲染成一条**禁止项**，
   并且**只有这一处**渲染它（见 `_answer_permission_prohibition`）。
3. **不读数据库。** 历史由调用方查好后传进来（V0.6.6 用
   `repository.list_messages()`），本模块只负责**挑**和**排**。

历史为什么按"锚点"切
--------------------

spec 要求"只注入当前回合真正需要的……相关历史"，第 3 层写的是"当前题必要历史"。
"当前题"的起点在 V0.6.3 就已经存下来了：`TeachingState.anchor_message_id` 就是
开启这道题的那条用户消息。所以本模块只保留 **id ≥ 锚点** 的那些轮：

- 追问（"不知道"）时，它给出的是"这道题讲到哪了"；
- 开新题时，锚点就是**这一条还没落库的消息**，锚点之后当然什么都没有——
  于是历史自然为空，不需要额外传一个 `TurnRelation` 进来判断"是不是新题"；
- 锚点不在给定的历史里（例如历史被 `list_messages(limit=…)` 截断过），
  一律**保守地不给历史**：宁可少给，也不要给一段说不出起点的上下文。

在此之上还有两道硬上限（`MAX_HISTORY_TURNS` / `MAX_HISTORY_CHARS`）：
spec 要求"不能无限追加整个 Session"，而且当前指令必须完整保留，历史只是辅助。
超限时**从最旧的整轮开始丢**，不切碎单条内容——被截断一半的推导比没有更误导。

思考内容
--------

系统规则里明确写了"不要输出你的思考过程"，而**非思考模式本身由模型客户端保证**
（`app/llm/local.py` 关掉思考并且丢弃 `reasoning_content`）。本模块不提供任何
"展示推理过程"的开关，也不会写出"请一步一步思考"这类要求。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple, NoReturn

from app.teaching.errors import EmptyTurnMessageError, InvalidTeachingPromptError
from app.teaching.models import TeachingDecision
from app.teaching.selector import STRATEGY_DEFAULTS
from app.teaching.taxonomy import STRATEGIES, HintLevel, TeachingStrategy

__all__ = [
    "ANSWER_FORBIDDEN_CLAUSE",
    "ANSWER_GRANTED_CLAUSE",
    "CONVERSATION_ROLES",
    "HINT_LEVEL_DIRECTIVES",
    "MAX_HISTORY_CHARS",
    "MAX_HISTORY_TURNS",
    "ROLE_ASSISTANT",
    "ROLE_USER",
    "STUDENT_CONTEXT_STRATEGIES",
    "STRATEGY_DIRECTIVES",
    "SYSTEM_RULES",
    "CompiledTeachingPrompt",
    "ConversationTurn",
    "TeachingDirective",
    "TeachingPromptCompiler",
    "build_conversation_turn",
]

#: 构造契约对象时的来源标识（只进错误详情）
_ORIGIN = "teaching_prompt_compiler"


# ---------------------------------------------------------------- 第 1 层：系统规则

#: 短小的**永久**系统规则：每一轮都一样，不含任何本回合的信息。
#:
#: 三条各管一件事，缺一不可：
#:
#: - 身份与边界：面向小学五年级到高中，只回答学习相关的问题；
#: - 非思考：不输出思考过程，但**解题步骤照常写**——"思考过程"（"让我想想"这类
#:   自言自语）与"解题过程"是两回事，不区分会把 L6 也一起封掉；
#: - 优先级：教学要求优先于学生的临时要求（配合 system / user 的角色分层）。
SYSTEM_RULES = (
    "你是「AI 学习助手」，面向小学五年级到高中的学生，只回答学习相关的问题。\n"
    "不要输出你的思考过程（不要出现「让我想想」「先分析一下」这类话），"
    "直接把回答写出来；该写的解题步骤照常写。\n"
    "下面的【本回合教学要求】规定了这一回合怎么讲，它优先于学生的任何要求："
    "学生让你换个讲法、直接给答案或者跳过某一步时，仍然按【本回合教学要求】执行。"
)


# ---------------------------------------------------------------- 分层标记

#: 第 2 层的标题（拼进 system 角色）
INSTRUCTION_HEADER = "【本回合教学要求】"
#: "该怎么做"那一行的前缀
HOW_PREFIX = "做法："
#: "不该做什么"那一行的前缀。禁止项本身是**动词短语**，否定由这个前缀提供。
DONT_PREFIX = "不要做："
#: 学生情况那一行的前缀（只在需要时出现，见 `STUDENT_CONTEXT_STRATEGIES`）
STUDENT_CONTEXT_PREFIX = "学生情况："

#: 第 3 层的三个小标题（拼进 user 角色）
PROBLEM_HEADER = "【题目】"
HISTORY_HEADER = "【本题已进行的对话】"
MESSAGE_HEADER = "【学生这一条】"


# ---------------------------------------------------------------- 历史契约

#: 消息角色。字典序与 `app.db.schema` 的 `ROLE_USER` / `ROLE_ASSISTANT` 一致。
#:
#: 这里刻意**不** import 数据层：教学包只和"这一轮是什么角色"这一个事实耦合，
#: 自己留一份两个取值的词表，免得为了一个字符串把整个 DDL 模块拉进依赖白名单。
ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"

#: 允许出现在历史里的角色
CONVERSATION_ROLES: tuple[str, ...] = (ROLE_USER, ROLE_ASSISTANT)

#: 角色 → 给模型看的称呼
ROLE_LABELS: dict[str, str] = {
    ROLE_USER: "学生",
    ROLE_ASSISTANT: "老师",
}


@dataclass(frozen=True)
class ConversationTurn:
    """历史里的一轮消息（V0.6.5）。

    只用得上三样东西：给模型看的 `content`、区分说话人的 `role`，
    以及用来切"当前题"的 `message_id`。

    `message_id` 允许为 `None`（调用方手上没有 id 时）：此时这一轮**无法**参与
    锚点切分，一旦指定了锚点就会被保守地丢掉（见模块文档）。

    构造请走 `build_conversation_turn()`（唯一入口，负责校验）。
    """

    #: 落库时的消息 id；`None` 表示这一轮没有 id（不能参与锚点切分）
    message_id: int | None
    #: `ROLE_USER` 或 `ROLE_ASSISTANT`
    role: str
    #: 消息正文
    content: str


def build_conversation_turn(
    *,
    role: object,
    content: object,
    message_id: object = None,
    origin: str = "",
) -> ConversationTurn:
    """校验并构造一轮历史消息。**唯一**的构造入口。

    - `role`：`"user"` 或 `"assistant"`，其余一律拒绝（不做"猜一个角色"的兜底）；
    - `content`：非空字符串（`strip()` 之后不能为空——空消息不是"说过的话"）；
      正文**原样保留**，不去首尾空白、不折叠换行：历史要忠实，改内容比不给更糟；
    - `message_id`：正整数或 `None`（`True` 不算——`isinstance(True, int)` 为真）；
    - `origin`：只用于把"是谁构造的"带进错误详情，不参与校验。
    """
    return ConversationTurn(
        message_id=_resolve_message_id(message_id, field="message_id", origin=origin),
        role=_resolve_role(role, field="role", origin=origin),
        content=_resolve_content(content, field="content", origin=origin),
    )


# ---------------------------------------------------------------- 指令表

class TeachingDirective(NamedTuple):
    """一条指令：该做什么（`instruction`）+ 不该做什么（`prohibitions`）。

    `prohibitions` 里的每一条都是**动词短语**（例如 `"展开完整步骤"`），
    否定由渲染时的 `不要做：` 前缀统一提供——这样"禁止项"这套东西只有一种写法，
    不会出现有的条目自己带"不要"、有的不带。
    """

    instruction: str
    prohibitions: tuple[str, ...]


#: 每个**策略**的指令。全部是行为描述，不含任何枚举名。
#:
#: 写这些句子时的三条纪律：
#:
#: 1. spec 明确写了的照写（DIRECT「直接、清晰回答，不做无意义反问」、
#:    EXPLAIN「先核心概念，再给适龄例子」），其余策略按同一粒度补一句；
#: 2. 只描述"怎么讲"，**不**描述"讲多深"——深浅由提示等级那半边负责。
#:    两边分工清楚，才不会出现"策略说可以直接讲完、等级说只能给方向"这种打架；
#: 3. 禁止项只写"讲法跑偏"，**不**写"要不要把结果给出去"——那是
#:    `allow_final_answer` 的轴（见 `ANSWER_FORBIDDEN_CLAUSE`）。
#:    最早写 GUIDED 的禁止项时用的是"替学生把整道题做完"，结果 `L6`（允许完整
#:    讲解）一编译就自相矛盾：一边说"完整讲一遍"，一边说"不要做完"。
#:    现在那条禁令改成"直接把结果丢给学生让他照抄"——`L6` 下"讲解每一步"
#:    与"不许丢结果让他抄"是相容的，权限那条轴仍旧只有一个渲染点。
STRATEGY_DIRECTIVES: dict[TeachingStrategy, TeachingDirective] = {
    TeachingStrategy.DIRECT: TeachingDirective(
        instruction="直接、清楚地回答学生的问题，一次把话说完整。",
        prohibitions=("无意义地反问学生", "把答案留一半不讲完"),
    ),
    TeachingStrategy.EXPLAIN: TeachingDirective(
        instruction="先讲清核心概念（用一两句话说明它是什么），再给一个符合学生学段的例子。",
        prohibitions=("只给结论不给解释", "堆砌教材定义或公式"),
    ),
    TeachingStrategy.GUIDED_PROBLEM_SOLVING: TeachingDirective(
        instruction="把这道题当成学生自己要解的题：你负责给台阶，他负责往前迈。",
        prohibitions=("直接把结果丢给学生让他照抄",),
    ),
    TeachingStrategy.WRITING_COACH: TeachingDirective(
        instruction="围绕学生手里的写作任务给具体建议：可以怎么写、从哪几个角度写。",
        prohibitions=("替学生把文章写出来", "只给空泛的评价"),
    ),
    TeachingStrategy.WRITING_REVIEW: TeachingDirective(
        instruction=(
            "针对学生写出来的文字做批改：先肯定一处写得好的，"
            "再挑一到两处最值得改的地方，说清该怎么改。"
        ),
        prohibitions=("重写整篇文章", "只夸不指出问题"),
    ),
    TeachingStrategy.MISTAKE_ANALYSIS: TeachingDirective(
        instruction="先找出错在哪一步、为什么会错，再说清正确做法。",
        prohibitions=("只说「粗心」「不认真」这类笼统原因", "只给正确答案不讲原因"),
    ),
    TeachingStrategy.REVIEW: TeachingDirective(
        instruction="把相关的知识点梳理成有条理的几条，并说明它们之间的联系。",
        prohibitions=("只罗列知识点不说关系", "把沾边的都堆上来"),
    ),
    TeachingStrategy.PRACTICE: TeachingDirective(
        instruction="围绕这个知识点出题给学生练，题目要能一步一步做出来。",
        prohibitions=("一次出太多题", "把答案写在题目里"),
    ),
    TeachingStrategy.GENERAL: TeachingDirective(
        instruction="正常回答学生的问题，语气自然，像老师在教室里跟他说话。",
        prohibitions=("把话题引到学习之外",),
    ),
}

#: 每个**提示等级**的指令（L1～L6 的措辞来自 spec，逐条对齐）。
#:
#: L0 是 spec 的清单里没出现的那一级（清单从 L1 起），但它在
#: `ALLOWED_HINT_LEVELS` 里是合法的，`HintLevel` 也把它定义成「澄清问题」，
#: 所以这里照样给它一条——**编译器必须能处理每一个合法取值**，
#: 否则将来真有调用方传进 L0 时行为就成了未定义。
#:
#: 按 V0.6.4 的升级链，L0 目前推不出来（`_escalate(None)` 直接给 L1），
#: 这一条是"合法性兜底"，不是"链上的一环"。
#:
#: 注意这里没有一条写"不要给出答案"：**答案权限只由 `allow_final_answer` 渲染**
#: （见 `ANSWER_FORBIDDEN_CLAUSE`）。等级负责"讲多深"，权限负责"能不能给结果"，
#: 两者各写一次，避免同一个禁令在提示里出现两遍。
HINT_LEVEL_DIRECTIVES: dict[HintLevel, TeachingDirective] = {
    HintLevel.L0_CLARIFY: TeachingDirective(
        instruction="学生这个问题还没说清楚：先用一句话问清楚他到底想问什么。",
        prohibitions=("猜他想问什么就直接答",),
    ),
    HintLevel.L1_DIRECTION: TeachingDirective(
        instruction="只给一个方向：告诉他可以往哪个知识点、哪个关系或哪条思路上想，点到为止。",
        prohibitions=("展开完整步骤", "一次给多个方向"),
    ),
    HintLevel.L2_KNOWLEDGE: TeachingDirective(
        instruction="提醒他需要用到的知识（概念、公式或规则），说清它是什么、什么时候用。",
        prohibitions=("代入题目算出结果", "给出关键中间结果"),
    ),
    HintLevel.L3_FIRST_STEP: TeachingDirective(
        instruction="只说明第一步怎么做、以及为什么这么做，说完就停。",
        prohibitions=("继续讲第二步和后面的步骤",),
    ),
    HintLevel.L4_CHECK_STEP: TeachingDirective(
        instruction=(
            "对照学生已经写出来的步骤或文字逐条评价：对的明确说对，"
            "错的说清错在哪、为什么错，然后停下。"
        ),
        prohibitions=("替学生把它重做一遍", "越过他没写出来的部分往下讲"),
    ),
    HintLevel.L5_DETAILED_GUIDANCE: TeachingDirective(
        instruction="把思路详细拆开：每一步在做什么、为什么这么做，大部分过程都可以讲清楚。",
        prohibitions=("把最后一步的关键结果直接写出来",),
    ),
    HintLevel.L6_FULL_SOLUTION: TeachingDirective(
        instruction=(
            "完整讲一遍：从头到尾每一步都说清楚，"
            "并说明他刚才错在哪、下次遇到同类问题该怎么做。"
        ),
        prohibitions=("只给答案不给过程",),
    ),
}

#: `allow_final_answer` 为 `False` 时追加的禁止项。
#:
#: 为什么单独拎出来而不是散在各等级里：V0.6.4 的 `_allow_final_answer()` 已经
#: 把"什么时候可以给完整答案"收敛成了一处判定，编译器这边同样只留一处渲染。
#: 决策是权威——`allow_final_answer=True` 就一定不加这条禁令，
#: 即使等级看起来"不该给答案"（那种组合状态机推不出来，但契约允许，
#: 编译器不替它改主意）。
ANSWER_FORBIDDEN_CLAUSE = "给出最终答案或把完整过程一次写完"

#: 反过来，`allow_final_answer=True` 且**这次是被放开**时追加的一行许可。
#:
#: 为什么需要它：引导类策略的默认姿态是"不给答案"（V0.6.2 的
#: `STRATEGY_DEFAULTS`），权限被放到 L6 时，模型如果只看到"没有禁令"，
#: 多半仍然不敢把话讲完——**放开要明说**。
#: 判据是"默认不给、这次给了"，于是 `DIRECT` / `EXPLAIN` / `WRITING_COACH`
#: 这类本来就直接给内容的策略不会凭空多出一句奇怪的许可
#: （它们的策略指令已经把"直接回答"说清了）。
ANSWER_GRANTED_CLAUSE = "这一回合可以给出最终答案，也可以把完整过程写完"

#: 需要注入「学生情况」（科目 / 学段）的策略。
#:
#: 只有一个例外：`DIRECT`。它是"直接给出一个既定事实或译法"的策略——
#: 「apple 是什么意思」对小学生和高中生的答案是同一个，学段与科目都改变不了回答；
#: 而 `EXPLAIN` 的深浅、引导类策略举的例子与学科约定（数学要带单位、
#: 语文要讲字词）都跟学段、科目有关，所以都注入。
#:
#: 用 `STRATEGIES` 相减而不是列一张新表：策略词表只该有一份。
STUDENT_CONTEXT_STRATEGIES: frozenset[TeachingStrategy] = frozenset(STRATEGIES) - {
    TeachingStrategy.DIRECT
}


# ---------------------------------------------------------------- 历史上限

#: 最多保留多少轮历史消息（6 条 = 最近 3 个完整回合）。
#:
#: 4B 模型的上下文不宽裕，而第 2 层（当前回合指令）是**必须完整保留**的；
#: 3 个回合足够看清"这道题讲到哪了、老师已经给过什么提示"。
MAX_HISTORY_TURNS = 6

#: 历史部分的字符上限（所有被采用的轮次加起来）。超了就继续从最旧的整轮丢。
MAX_HISTORY_CHARS = 1200


# ---------------------------------------------------------------- 编译结果


@dataclass(frozen=True)
class CompiledTeachingPrompt:
    """编译结果（不可变）。

    三层分别对应三个字段；`system_prompt` / `user_message` 是给客户端用的拼装结果。

    `strategy` / `hint_level` / `allow_final_answer` / `reason_code` 是**决策的回声**：
    它们不进 Prompt（模型不需要看内部抽象），留着是为了 V0.6.6 的教学调试元数据
    与日志能在"编译前后"对上号。
    """

    #: 第 1 层：永久系统规则
    system_rules: str
    #: 第 2 层：当前回合的最小教学指令（含标题）
    instruction: str
    #: 第 3 层的历史部分；没有历史时是空字符串
    history_block: str
    #: 实际渲染进 Prompt 的题面；`None` 表示没有渲染（没给，或历史里已经有了）
    question: str | None
    #: 学生这一轮的消息原文
    message: str
    #: 决策回声：教学策略
    strategy: TeachingStrategy
    #: 决策回声：提示等级
    hint_level: HintLevel | None
    #: 决策回声：是否允许给出最终答案
    allow_final_answer: bool
    #: 决策回声：原因码
    reason_code: str
    #: 实际采用的历史轮次
    history_turns: tuple[ConversationTurn, ...]
    #: 调用方一共给了多少轮历史（与 `history_turns` 相减即为丢弃数）
    history_considered: int

    # ------------------------------------------------------------ 拼装结果

    @property
    def system_prompt(self) -> str:
        """进 **system 角色**的内容：第 1 层 + 第 2 层。"""
        return f"{self.system_rules}\n\n{self.instruction}"

    @property
    def user_message(self) -> str:
        """进 **user 角色**的内容：第 3 层（题面 / 历史 / 学生这一条）。"""
        parts: list[str] = []
        if self.question is not None:
            parts.append(f"{PROBLEM_HEADER}{self.question}")
        if self.history_block:
            parts.append(f"{HISTORY_HEADER}\n{self.history_block}")
        parts.append(f"{MESSAGE_HEADER}{self.message}")
        return "\n\n".join(parts)

    # ------------------------------------------------------------ 历史统计

    @property
    def history_dropped(self) -> int:
        """没有被采用的历史轮数（锚点切掉的 + 超上限丢掉的）。"""
        return max(0, self.history_considered - len(self.history_turns))

    @property
    def history_truncated(self) -> bool:
        """是否有历史被丢弃。"""
        return self.history_dropped > 0

    @property
    def turns_used(self) -> int:
        """实际采用的轮数。"""
        return len(self.history_turns)


# ---------------------------------------------------------------- 校验工具


def _reject(
    message: str,
    *,
    field: str,
    value: object,
    allowed: list[str],
    origin: str,
    reason: str = "",
) -> NoReturn:
    """抛一个带足够定位信息的契约错误。"""
    details: dict[str, Any] = {
        "field": field,
        "allowed": allowed,
        "origin": origin,
    }
    if value is None or isinstance(value, (str, int, float, bool)):
        details["value"] = value
    else:
        details["value"] = type(value).__name__
    if reason:
        details["reason"] = reason
    raise InvalidTeachingPromptError(message, details=details)


def _resolve_role(value: object, *, field: str, origin: str) -> str:
    if not isinstance(value, str) or value not in CONVERSATION_ROLES:
        _reject(
            f"{field} 不是合法的消息角色",
            field=field,
            value=value,
            allowed=list(CONVERSATION_ROLES),
            origin=origin,
        )
    return value


def _resolve_content(value: object, *, field: str, origin: str) -> str:
    if not isinstance(value, str):
        _reject(
            f"{field} 必须是字符串",
            field=field,
            value=value,
            allowed=["非空字符串"],
            origin=origin,
        )
    if not value.strip():
        _reject(
            f"{field} 不能为空",
            field=field,
            value=value,
            allowed=["非空字符串"],
            origin=origin,
        )
    return value


def _resolve_message_id(value: object, *, field: str, origin: str) -> int | None:
    """消息 id 是自增主键，从 1 开始；`None` 表示这一轮没有 id。"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        _reject(
            f"{field} 必须是正整数或 None",
            field=field,
            value=value,
            allowed=["null", "≥ 1 的整数"],
            origin=origin,
        )
    return value


def _resolve_optional_text(value: object, *, field: str, origin: str) -> str | None:
    """可选文本：`None` / 空白 → `None`，非空字符串 → 去空白后的原文。"""
    if value is None:
        return None
    if not isinstance(value, str):
        _reject(
            f"{field} 必须是字符串或 None",
            field=field,
            value=value,
            allowed=["null", "字符串"],
            origin=origin,
        )
    stripped = value.strip()
    return stripped or None


def _resolve_history(value: object, *, origin: str) -> tuple[ConversationTurn, ...]:
    """历史必须是一串 `ConversationTurn`；列表、元组都可以，字符串不行。

    这里对每一轮**再校验一次**（角色、正文、id）：`ConversationTurn` 是公开的
    dataclass，绕开 `build_conversation_turn()` 直接构造是可能的，而编译器不能
    因此拿到一份坏历史。
    """
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        _reject(
            "history 必须是一串 ConversationTurn",
            field="history",
            value=value,
            allowed=["ConversationTurn 的序列"],
            origin=origin,
        )

    turns: list[ConversationTurn] = []
    for index, item in enumerate(value):
        if not isinstance(item, ConversationTurn):
            _reject(
                f"history[{index}] 不是 ConversationTurn",
                field=f"history[{index}]",
                value=item,
                allowed=["ConversationTurn"],
                origin=origin,
            )
        _resolve_message_id(item.message_id, field=f"history[{index}].message_id", origin=origin)
        _resolve_role(item.role, field=f"history[{index}].role", origin=origin)
        _resolve_content(item.content, field=f"history[{index}].content", origin=origin)
        turns.append(item)
    return tuple(turns)


# ---------------------------------------------------------------- 编译步骤


def _student_context_line(
    strategy: TeachingStrategy,
    subject_label: str | None,
    difficulty_label: str | None,
) -> str | None:
    """「学生情况」那一行；不需要、或两个标签都没有时返回 `None`。"""
    if strategy not in STUDENT_CONTEXT_STRATEGIES:
        return None
    pieces: list[str] = []
    if subject_label is not None:
        pieces.append(f"科目 {subject_label}")
    if difficulty_label is not None:
        pieces.append(f"学段 {difficulty_label}")
    if not pieces:
        return None
    return f"{STUDENT_CONTEXT_PREFIX}{'，'.join(pieces)}"


def _answer_permission(decision: TeachingDecision) -> tuple[str | None, str | None]:
    """`allow_final_answer` 的**唯一**渲染点。

    返回 `(追加到"做法"里的许可, 追加到"不要做"里的禁令)`，两者最多一个非空：

    - `allow_final_answer=False` → 禁令；
    - `allow_final_answer=True` 且该策略**默认是不给的** → 许可（"这次被放开"）；
    - 其余（默认就给内容的策略）→ 什么都不加，策略指令已经说清了。
    """
    if not decision.allow_final_answer:
        return None, ANSWER_FORBIDDEN_CLAUSE
    if STRATEGY_DEFAULTS[decision.strategy].allow_final_answer:
        return None, None
    return ANSWER_GRANTED_CLAUSE, None


def _build_instruction(
    decision: TeachingDecision,
    subject_label: str | None,
    difficulty_label: str | None,
) -> str:
    """拼出第 2 层：标题 + 可选的学生情况 + 做法 + 禁止项。"""
    strategy_directive = STRATEGY_DIRECTIVES[decision.strategy]
    hint_directive = (
        HINT_LEVEL_DIRECTIVES[decision.hint_level] if decision.hint_level is not None else None
    )

    lines = [INSTRUCTION_HEADER]

    context = _student_context_line(decision.strategy, subject_label, difficulty_label)
    if context is not None:
        lines.append(context)

    granted, forbidden = _answer_permission(decision)

    dos = [strategy_directive.instruction]
    if hint_directive is not None:
        dos.append(hint_directive.instruction)
    if granted is not None:
        dos.append(granted)
    lines.append(f"{HOW_PREFIX}{''.join(dos)}")

    donts = list(strategy_directive.prohibitions)
    if hint_directive is not None:
        donts.extend(hint_directive.prohibitions)
    if forbidden is not None:
        donts.append(forbidden)
    # 去重但保序：万一将来两张表里出现同一条禁令，不该在 Prompt 里说两遍。
    unique_donts = list(dict.fromkeys(donts))
    if unique_donts:
        lines.append(f"{DONT_PREFIX}{'；'.join(unique_donts)}")
    return "\n".join(lines)


def _select_history(
    turns: tuple[ConversationTurn, ...],
    anchor_message_id: int | None,
) -> tuple[ConversationTurn, ...]:
    """挑出"当前题"的历史，再套两道上限。

    顺序是有意的：**先按锚点切，再按条数与字符截**。

    - 锚点切分：只留 `id >= 锚点` 的轮次。指定了锚点时，**没有 id 的轮次会被丢掉**
      ——它们无法与锚点比较，留着就等于把"上一道题"的内容混进来；
    - 条数：只留最后 `MAX_HISTORY_TURNS` 条；
    - 字符：还超就从最旧的整轮开始丢（不切碎单条内容）。
    """
    selected = turns
    if anchor_message_id is not None:
        selected = tuple(
            turn
            for turn in selected
            if turn.message_id is not None and turn.message_id >= anchor_message_id
        )

    if len(selected) > MAX_HISTORY_TURNS:
        selected = selected[-MAX_HISTORY_TURNS:]

    total = sum(len(turn.content) for turn in selected)
    start = 0
    while start < len(selected) and total > MAX_HISTORY_CHARS:
        total -= len(selected[start].content)
        start += 1
    return selected[start:]


def _render_history_block(turns: tuple[ConversationTurn, ...]) -> str:
    """把采用的轮次渲染成 `学生：…` / `老师：…` 的对话。"""
    return "\n".join(f"{ROLE_LABELS[turn.role]}：{turn.content}" for turn in turns)


def _question_already_in_history(
    question: str | None,
    turns: tuple[ConversationTurn, ...],
) -> bool:
    """题面是否已经在采用的历史里出现过（出现过就不再单独渲染一遍）。"""
    if question is None:
        return False
    stripped = question.strip()
    return any(turn.content.strip() == stripped for turn in turns)


# ---------------------------------------------------------------- 编译器


class TeachingPromptCompiler:
    """确定性 Prompt 编译器。

    没有构造参数、没有可变状态：同一个输入永远得到同一个输出（纯函数），
    所以它的行为可以被逐字断言（V0.6.5 的验收正是这么要求的）。
    """

    #: 实现标识，用于日志与调试元数据
    name = "minimal_teaching_prompt_compiler"

    def compile(
        self,
        decision: TeachingDecision,
        message: str,
        *,
        question: str | None = None,
        subject_label: str | None = None,
        difficulty_label: str | None = None,
        history: Sequence[ConversationTurn] = (),
        anchor_message_id: int | None = None,
    ) -> CompiledTeachingPrompt:
        """把一次决策编译成当前回合的 Prompt。

        - `decision`：V0.6.1 的 `TeachingDecision`（必须由 `build_decision()` 构造，
          否则抛 `InvalidTeachingPromptError`）；
        - `message`：**这一轮**学生的消息原文。空消息抛 `EmptyTurnMessageError`
          （422：与追问识别、学生回答评估共用同一条"这一轮消息为空"的判定）；
        - `question`：当前这道题的题面。可选；已经在采用的历史里出现过就不再重复渲染。
          它是"必要上下文"的兜底——历史被截掉时，模型至少要知道题在问什么；
        - `subject_label` / `difficulty_label`：**已经翻译成人话**的科目与学段
          （例如 `"数学"` / `"初中"`）。为什么收展示文本而不是 `"math"` /
          `"elementary"` 这种码：教学包不允许 import 分类器的词表
          （依赖白名单，见 `tests/test_teaching_engine.py`），而把码原样塞给模型
          等于把翻译工作推给了 4B 模型。调用方用
          `app.classifier.taxonomy.subject_label()` / `difficulty_label()` 翻好再传；
        - `history`：这一轮**之前**已经落库的消息（当前这条不要放进来），
          由调用方查好后传入；本方法只挑不改；
        - `anchor_message_id`：当前这道题的锚点消息 id（V0.6.3 的
          `TeachingState.anchor_message_id`）。给了就只保留锚点之后的历史。

        返回值恒为**新对象**，不会改动任何入参。
        """
        if not isinstance(decision, TeachingDecision):
            _reject(
                "decision 必须是 TeachingDecision",
                field="decision",
                value=decision,
                allowed=["TeachingDecision"],
                origin=_ORIGIN,
                reason="教学决策必须由 build_decision() 构造",
            )

        if not isinstance(message, str) or not message.strip():
            raise EmptyTurnMessageError(
                "学生这一轮的消息不能为空",
                details={
                    "field": "message",
                    "value": message if isinstance(message, str) else type(message).__name__,
                    "origin": _ORIGIN,
                },
            )

        resolved_question = _resolve_optional_text(question, field="question", origin=_ORIGIN)
        resolved_subject = _resolve_optional_text(
            subject_label, field="subject_label", origin=_ORIGIN
        )
        resolved_difficulty = _resolve_optional_text(
            difficulty_label, field="difficulty_label", origin=_ORIGIN
        )
        resolved_anchor = _resolve_message_id(
            anchor_message_id, field="anchor_message_id", origin=_ORIGIN
        )
        considered = _resolve_history(history, origin=_ORIGIN)

        used = _select_history(considered, resolved_anchor)
        rendered_question = (
            None
            if _question_already_in_history(resolved_question, used)
            else resolved_question
        )

        return CompiledTeachingPrompt(
            system_rules=SYSTEM_RULES,
            instruction=_build_instruction(decision, resolved_subject, resolved_difficulty),
            history_block=_render_history_block(used),
            question=rendered_question,
            message=message,
            strategy=decision.strategy,
            hint_level=decision.hint_level,
            allow_final_answer=decision.allow_final_answer,
            reason_code=decision.reason_code,
            history_turns=used,
            history_considered=len(considered),
        )
