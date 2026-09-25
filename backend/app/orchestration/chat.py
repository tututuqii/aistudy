"""聊天业务编排层（V0.6.6）：把"怎么教"真正接进生成流程。

固定的链路（V0.6.6 spec 原文）
-----------------------------

```text
收到用户消息
→ 读取 Session 与 TeachingState
→ 判断 NEW_QUESTION / FOLLOW_UP / CONTROL
→ 必要时运行 QuestionClassifier
→ 必要时评估学生回答
→ Teaching Engine / State Machine
→ TeachingDecision
→ Teaching Prompt Compiler
→ LocalLLMClient
→ 流式返回最终内容
→ 保存消息元数据
→ 更新 TeachingState
```

分成两段实现，中间夹着"调模型生成回答"这一步（那是路由层的事，
因为普通与流式的调用方式不同）：

- `prepare(message, session=…)`：走完到**编译出 Prompt** 为止，纯计算 + 少量读库，
  **不调生成模型**；
- `save(prepared, answer=…)`：回答拿到之后落库——消息元数据与教学状态
  **在同一个事务里**写（`append_turn_with_state`），所以不会出现
  "消息存了、状态没推进"这种半更新。

三个关键设计
------------

**一、只有"接着这道题讲"才走状态机。**
`FOLLOW_UP` 与 `CONTROL` 都表示"还在当前这道题上"（学生说"不知道"，
或说"直接告诉我答案"），此时策略沿用当前状态、由 V0.6.4 的状态机推进提示等级，
**不重新分类**（spec 说的"必要时运行 QuestionClassifier"就是这个意思）。
其余情况一律当作开新题：分类 → 选择器 → 新决策。

**二、新题不带旧题历史。**
开新题时传给编译器的是**空历史**：上一道题的对话不该混进这一道题的教学指令里。
追问时反过来——传入完整历史 + 当前题的锚点，由 V0.6.5 的编译器切出"本题历史"，
并把题面作为"历史被截掉时的兜底"一起给出。

**三、任何一环降级都不许把问答带崩。**
分类器、回合判定、学生回答评估三处都可能调 4B 模型，都可能失败。
分类器失败 → `safe_fallback`（other / general）；判定与评估失败 → 返回 `None`，
由状态机按"什么都没判出来"处理。唯一照常上抛的是 `asyncio.CancelledError`。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from fastapi import Depends

from app.admin.deps import get_runtime_settings
from app.classifier.base import QuestionClassifier
from app.classifier.fallback import safe_fallback
from app.classifier.models import QuestionClassification
from app.classifier.service import get_question_classifier
from app.classifier.taxonomy import (
    DIFFICULTY_ELEMENTARY,
    DIFFICULTY_JUNIOR,
    DIFFICULTY_SENIOR,
    difficulty_label,
    subject_label,
)
from app.core.logging import get_logger
from app.db.deps import get_app_settings, get_repository
from app.db.repository import (
    MessageMetadata,
    Repository,
    SessionRecord,
    TeachingStateWrite,
)
from app.db.schema import SUBJECT_LABELS
from app.llm.base import LLMClient
from app.llm.provider import get_llm_client
from app.profile.recorder import LearningEventRecorder
from app.teaching.compiler import (
    ROLE_USER,
    CompiledTeachingPrompt,
    ConversationTurn,
    TeachingPromptCompiler,
    build_conversation_turn,
)
from app.teaching.evaluation import (
    StudentResponseEvaluator,
    build_student_response_evaluator,
)
from app.teaching.models import TeachingDecision
from app.teaching.selector import select_decision
from app.teaching.service import (
    TeachingStateService,
    build_teaching_state_service,
)
from app.teaching.state import TeachingState
from app.teaching.state_machine import TeachingStateMachine, TeachingTransition
from app.teaching.taxonomy import (
    StudentResponseStatus,
    TeachingStateStatus,
    TeachingStrictness,
    TurnRelation,
    hint_level_label,
    strategy_label,
)

__all__ = [
    "ChatOrchestrator",
    "PreparedTurn",
    "TeachingDebug",
    "build_chat_orchestrator",
    "get_chat_orchestrator",
]

logger = get_logger(__name__)

#: 家长配置的年级 → 分类器学段（V1.0）。
#:
#: 为什么这张表放在编排层：年级是**家长填的**（`app.admin.taxonomy` 的代码），
#: 学段是**分类器的词表**（`app.classifier.taxonomy`）。编排层是仓库里唯一
#: 允许同时认识两者的地方（`app.classifier` 与 `app.teaching` 只能在这里相遇），
#: 所以"把家长的话翻译成教学听得懂的词"也只需要在这里做一次。
_STUDENT_GRADE_DIFFICULTY: dict[str, str] = {
    "grade5": DIFFICULTY_ELEMENTARY,
    "grade6": DIFFICULTY_ELEMENTARY,
    "grade7": DIFFICULTY_JUNIOR,
    "grade8": DIFFICULTY_JUNIOR,
    "grade9": DIFFICULTY_JUNIOR,
    "grade10": DIFFICULTY_SENIOR,
    "grade11": DIFFICULTY_SENIOR,
    "grade12": DIFFICULTY_SENIOR,
}

#: 构造契约对象时的来源标识（只进错误详情）
_ORIGIN = "chat_orchestrator"

#: "还在当前这道题上"的两种回合关系。`CONTROL`（比如"直接告诉我答案"）也走这条路：
#: 它与追问一样是"对当前这道题说的话"，真正决定要不要给答案的是 V0.6.4 的
#: `StudentResponseStatus` 与状态机的 `failed_attempts` 门槛。
_CONTINUING_RELATIONS: frozenset[TurnRelation] = frozenset(
    {TurnRelation.FOLLOW_UP, TurnRelation.CONTROL}
)


@dataclass(frozen=True)
class TeachingDebug:
    """这一轮教学决策的**调试元数据**（受配置控制，默认不外发）。

    V0.6.6 要求开发环境能看到 `strategy` / `hint_level` / `allow_final_answer` /
    `reason_code` 四项，方便对着人工验收单逐条核对；学生正式 UI 默认不显示
    （`TEACHING_DEBUG=false`，见 `app.core.config.Settings.teaching_debug`）。

    这只是**给人和调试**看的：模型永远看不到这些内部抽象（那是 V0.6.5
    编译器的职责），入参里的 `strategy` 等也只是决策的回声。
    """

    relation: str
    question_type: str | None
    classification_source: str | None
    evaluation: str | None
    strategy: str
    hint_level: str | None
    allow_final_answer: bool
    reason_code: str
    state_status: str | None
    is_new_question: bool
    history_turns: int
    history_dropped: int

    def to_dict(self) -> dict[str, Any]:
        """转成可以直接塞进响应/事件的普通结构（附中文名，方便肉眼核对）。"""
        return {
            "relation": self.relation,
            "question_type": self.question_type,
            "classification_source": self.classification_source,
            "evaluation": self.evaluation,
            "strategy": self.strategy,
            "strategy_label": strategy_label(_strategy_of(self.strategy)),
            "hint_level": self.hint_level,
            "hint_level_label": hint_level_label(_hint_level_of(self.hint_level)),
            "allow_final_answer": self.allow_final_answer,
            "reason_code": self.reason_code,
            "state_status": self.state_status,
            "is_new_question": self.is_new_question,
            "history_turns": self.history_turns,
            "history_dropped": self.history_dropped,
        }


def _strategy_of(name: str):  # type: ignore[no-untyped-def]
    """按成员名取策略枚举——只用于取中文名，取不到就退回 GENERAL。"""
    from app.teaching.taxonomy import TeachingStrategy

    try:
        return TeachingStrategy[name]
    except KeyError:  # pragma: no cover - 只可能是枚举被改动
        return TeachingStrategy.GENERAL


def _hint_level_of(name: str | None):  # type: ignore[no-untyped-def]
    """按成员名取提示等级枚举；`None` 原样返回。"""
    if name is None:
        return None
    from app.teaching.taxonomy import HintLevel

    try:
        return HintLevel[name]
    except KeyError:  # pragma: no cover
        return None


@dataclass(frozen=True)
class PreparedTurn:
    """`prepare()` 的结果：这一轮该发什么 Prompt，以及"这一轮是怎么定的"。

    `session` 为 `None` 表示这次问答没带 `session_id`（与 V0.3 一致）：
    照常做教学决策、照常编译 Prompt，但**不落库、不写教学状态**——没有那段学习，
    就没有地方记。
    """

    #: 这一轮归属的学习记录；没带 session_id 时为 None
    session: SessionRecord | None
    #: 学生这一轮的原始消息（已去首尾空白）
    message: str
    #: 进 **system 角色**的内容：永久系统规则 + 本回合教学指令
    system_prompt: str
    #: 进 **user 角色**的内容：本题历史 + 学生这一条
    user_message: str
    #: 调试元数据
    debug: TeachingDebug

    # --- 下面这些是 `save()` 需要的中间产物，路由层不必关心 -----------------
    decision: TeachingDecision
    relation: TurnRelation
    evaluation: StudentResponseStatus | None
    transition: TeachingTransition | None
    state: TeachingState | None
    compiled: CompiledTeachingPrompt

    #: 这一轮的科目（分类器给的；调用方直接指定题型时退回 Session 的科目）。
    #: V0.9 的学习画像用它算知识点：`(科目, 题型)` 是唯一确定性的知识点信号。
    subject: str | None = None

    @property
    def is_new_question(self) -> bool:
        """这一轮是否开启了一道新题（决定教学状态是"新开"还是"推进"）。"""
        return self.debug.is_new_question


class ChatOrchestrator:
    """普通与流式聊天**共用**的业务编排。

    所有依赖从构造函数注入，测试可以塞临时数据库 + 假分类器 + 假模型客户端，
    不需要真实模型、真实网络或 API Key。

    本身无状态：同一个输入与同一份库状态，`prepare()` 的结果一致。
    """

    def __init__(
        self,
        *,
        repository: Repository,
        classifier: QuestionClassifier,
        state_service: TeachingStateService,
        evaluator: StudentResponseEvaluator,
        compiler: TeachingPromptCompiler,
        state_machine: TeachingStateMachine,
        recorder: LearningEventRecorder | None = None,
        debug: bool = False,
        strictness: TeachingStrictness | None = None,
        student_grade: str | None = None,
    ) -> None:
        self._repository = repository
        self._classifier = classifier
        self._state_service = state_service
        self._evaluator = evaluator
        self._compiler = compiler
        self._state_machine = state_machine
        #: 学习画像写入器（V0.9）。为 None 时不记画像——直接构造编排器的
        #: 单元测试不必关心画像；线上由 `build_chat_orchestrator` 注入。
        self._recorder = recorder
        #: 教学严格程度（V1.0）。`None` = 标准档 = V0.6.4 起的冻结行为。
        #: 它只被递给状态机的 `advance()`，**不**参与策略选择与 Prompt 编译。
        self._strictness = strictness
        #: 家长填的年级代码（V1.0）。追问回合不重新分类、学段本来"无从得知"，
        #: 有了它就能补上；空 = 未配置 = 与 V0.9 一样不给这一行。
        self._student_grade = (student_grade or "").strip() or None
        self.debug = bool(debug)

    # ------------------------------------------------------------ 链路前半段

    async def prepare(
        self,
        message: str,
        *,
        session: SessionRecord | None = None,
        question_type: str | None = None,
        problem_context: str | None = None,
    ) -> PreparedTurn:
        """走完"从学生消息到一条可发给模型的 Prompt"。

        不调生成模型——调用哪个接口（一次性 / 流式）由路由决定，
        但**教学决策与 Prompt 只有这一条路径**。

        `question_type` 是"调用方比分类器更清楚这是什么题"的出口（V0.6.7）：
        错题分析入口已经知道学生上传的就是错题，再让分类器猜一遍既浪费一次
        模型调用，又可能猜成 `problem_solving`——那样 `MISTAKE_ANALYSIS` 的
        教学策略就被冲掉了。给了它就不调分类器，直接用；
        **只在开新题时生效**，续问依然沿用当前状态（由状态机推进提示等级）。

        `problem_context` 是"题面不由学生这一条消息承担"时的出口（V0.6.7）。
        聊天入口里，学生发的那句话本身就是题目（"勾股定理是什么"），
        所以题面就是它、不必额外给。错题分析不是：学生上传的图里已经写明题目，
        他随后说的一句话（"我不会"）**不是题目**——如果只把这句话当题面，
        模型根本不知道要讲哪道题，更谈不上"先指出最早错在哪一步"。
        所以错题入口把识别出来的题干、学生已写的步骤、疑似错误步骤一起
        作为题面传进来。给了它就**每一轮都用它**（聊天入口不传，行为不变）。
        """
        text = message.strip()

        state = await self._load_state(session)
        relation = await self._resolve_relation(session, text)
        history = await self._load_history(session)

        continues = (
            state is not None
            and state.is_active
            and relation in _CONTINUING_RELATIONS
        )

        classification: QuestionClassification | None = None
        evaluation: StudentResponseStatus | None = None
        transition: TeachingTransition | None = None

        if continues and state is not None:
            # 接着这道题讲：策略沿用当前状态，由状态机推进提示等级。
            # 判"学生这一句答得怎么样"要用到题面——判不出时评估器自己会降级。
            evaluation = await self._evaluate(text, question=self._problem_for(
                history, state.anchor_message_id, problem_context
            ))
            transition = self._state_machine.advance(state, evaluation, self._strictness)
            decision = transition.decision
        elif question_type is not None:
            # 开新题且类型已由调用方给定：跳过分类器，直接走选择器。
            decision = select_decision(question_type)
        else:
            # 开新题：分类 → 选择器 → 初始决策。
            classification = await self._classify(text)
            decision = select_decision(classification.question_type)

        compiled = self._compile(
            decision,
            text,
            session=session,
            state=state,
            history=history,
            continues=continues,
            classification=classification,
            problem_context=problem_context,
        )

        debug = TeachingDebug(
            relation=relation.name,
            question_type=(
                question_type
                if question_type is not None
                else (
                    classification.question_type
                    if classification is not None
                    else None
                )
            ),
            classification_source=(
                # `caller` = "类型由调用方给定，没走分类器"（V0.6.7 的错题入口）
                "caller"
                if question_type is not None
                else (classification.source if classification is not None else None)
            ),
            evaluation=evaluation.name if evaluation is not None else None,
            strategy=decision.strategy.name,
            hint_level=None if decision.hint_level is None else decision.hint_level.name,
            allow_final_answer=decision.allow_final_answer,
            reason_code=decision.reason_code,
            state_status=self._next_state_status(continues, transition),
            is_new_question=not continues,
            history_turns=compiled.turns_used,
            history_dropped=compiled.history_dropped,
        )
        logger.info(
            "本轮教学决策 | relation=%s | new=%s | strategy=%s | hint=%s | "
            "allow_answer=%s | reason=%s | history=%d(丢%d)",
            debug.relation,
            debug.is_new_question,
            debug.strategy,
            debug.hint_level or "-",
            debug.allow_final_answer,
            debug.reason_code,
            debug.history_turns,
            debug.history_dropped,
        )

        return PreparedTurn(
            session=session,
            message=text,
            system_prompt=compiled.system_prompt,
            user_message=compiled.user_message,
            debug=debug,
            decision=decision,
            relation=relation,
            evaluation=evaluation,
            transition=transition,
            state=state,
            compiled=compiled,
            subject=(
                # 分类器判出科目就用它；没判出来（规则命中但没提科目）回落
                # **会话科目**——学生开学习记录时已经选过科目，这是确定信息，
                # 不回落只会让画像多出一堆「未标注」的知识点。
                (classification.subject if classification is not None else None)
                or (session.subject if session is not None else None)
            ),
        )

    # ------------------------------------------------------------ 链路后半段

    async def save(
        self,
        prepared: PreparedTurn,
        *,
        answer: str,
        provider: str | None,
        request_id: str = "",
        duration_ms: int = 0,
    ) -> None:
        """回答拿到之后落库：消息元数据 + 教学状态，**同一个事务**。

        只有**模型完整答完**才会走到这里（失败、取消、空回答都不调用），
        所以"半截历史"与"状态跑到回答前面去了"都不会发生。

        没带 session 的问答直接返回：没有那段学习，就没有地方记。
        """
        session = prepared.session
        if session is None:
            return

        _user_message, assistant_message, _state = await asyncio.to_thread(
            self._repository.append_turn_with_state,
            session_id=session.id,
            user_content=prepared.message,
            assistant_content=answer,
            provider=provider,
            metadata=self._metadata_for(prepared),
            state=self._state_write_for(prepared),
        )
        # V0.9：画像写入走幂等键、**失败不影响回答**——单独调用，不掺进上面
        # 那个事务（消息与教学状态的一致性规则是冻结的）。
        self._record_profile(
            prepared,
            student_id=session.student_id,
            assistant_message_id=assistant_message.id,
            duration_ms=duration_ms,
        )
        logger.info(
            "回合已保存（含教学元数据与状态） | request_id=%s | session_id=%s | "
            "strategy=%s | hint=%s | state=%s",
            request_id or "-",
            session.id,
            prepared.decision.strategy.name,
            prepared.debug.hint_level or "-",
            prepared.debug.state_status or "-",
        )

    # ------------------------------------------------------------ 学习画像（V0.9）

    def _record_profile(
        self,
        prepared: PreparedTurn,
        *,
        student_id: str,
        assistant_message_id: int,
        duration_ms: int,
    ) -> None:
        """把这一轮写进学习画像。

        - 提示等级取**本回合决策**的等级（没有等级 → None → 「未标注」桶）；
        - 对错判定取本轮评估结果：只有真的评过才有「作答」事件——
          评估降级时 `evaluation` 是 None，这里**不猜**；
        - 画像写入是幂等的（键挂在助手消息 id 上），失败只记日志。
        """
        if self._recorder is None:
            return
        evaluation = prepared.evaluation
        self._recorder.record_turn(
            student_id=student_id,
            assistant_message_id=assistant_message_id,
            session_id=prepared.session.id if prepared.session else None,
            subject=prepared.subject,
            question_type=prepared.debug.question_type,
            hint_level=(
                None
                if prepared.decision.hint_level is None
                else int(prepared.decision.hint_level.value)
            ),
            evaluation_success=(
                None if evaluation is None else evaluation.name == "CORRECT"
            ),
            duration_ms=duration_ms,
        )

    # ------------------------------------------------------------ 内部：读

    async def _load_state(self, session: SessionRecord | None) -> TeachingState | None:
        if session is None:
            return None
        return await asyncio.to_thread(self._state_service.load, session.id)

    async def _resolve_relation(
        self, session: SessionRecord | None, text: str
    ) -> TurnRelation:
        """没有 Session 就没有"上一题"，一律算新题，也不必为此调模型。"""
        if session is None:
            return TurnRelation.NEW_QUESTION
        return await self._state_service.resolve_turn(session.id, text)

    async def _load_history(
        self, session: SessionRecord | None
    ) -> tuple[ConversationTurn, ...]:
        if session is None:
            return ()
        records = await asyncio.to_thread(self._repository.list_messages, session.id)
        return tuple(
            build_conversation_turn(
                message_id=record.id,
                role=record.role,
                content=record.content,
            )
            for record in records
        )

    # ------------------------------------------------------------ 内部：判

    async def _classify(self, text: str) -> QuestionClassification:
        """分类失败一律降级成安全兜底，绝不把问答带崩。"""
        try:
            return await self._classifier.classify(text)
        except Exception:
            logger.exception("问题分类失败，改用安全兜底 | message_chars=%d", len(text))
            return safe_fallback(text, reason="分类器未预期失败", origin=_ORIGIN)

    async def _evaluate(
        self, text: str, *, question: str | None
    ) -> StudentResponseStatus | None:
        """学生回答评估失败一律降级成"判不出"（None），由状态机兜住。"""
        try:
            return await self._evaluator.evaluate(text, question=question)
        except Exception:
            logger.exception(
                "学生回答评估失败，按判不出处理 | message_chars=%d", len(text)
            )
            return None

    # ------------------------------------------------------------ 内部：编译

    def _compile(
        self,
        decision: TeachingDecision,
        text: str,
        *,
        session: SessionRecord | None,
        state: TeachingState | None,
        history: tuple[ConversationTurn, ...],
        continues: bool,
        classification: QuestionClassification | None,
        problem_context: str | None = None,
    ) -> CompiledTeachingPrompt:
        """把决策编译成本回合的 Prompt。

        新题：**不带旧题历史**（上一道题的对话不该混进来），题面默认就是学生这一条，
        所以聊天入口不额外给 `question`（给了会与"学生这一条"重复）；
        错题入口例外——它的题面是识别出来的题目，不是学生这句话，于是明确给出。

        追问：带完整历史 + 当前题锚点，编译器切出本题历史；
        同时把**锚定的那道题的题面**作为兜底给出——历史被截断时，
        模型至少要知道题在问什么。

        `problem_context` 只要给了就**每一轮都用它**：它描述的是"这道题是什么、
        学生当时错在哪"，不随回合变化；而锚点兜底只在聊天入口（没给它）时生效。
        """
        subject: str | None = None
        difficulty: str | None = None
        if classification is not None:
            subject = subject_label(classification.subject)
            difficulty = difficulty_label(classification.difficulty)
        elif session is not None:
            # 追问不重新分类，用这段学习的科目兜底；学段看家长填的年级（V1.0），
            # 没填过就仍然不给——**不猜**学生的学段。
            subject = SUBJECT_LABELS.get(session.subject)
            difficulty = self._difficulty_from_grade()

        if continues and state is not None:
            return self._compiler.compile(
                decision,
                text,
                question=self._problem_for(
                    history, state.anchor_message_id, problem_context
                ),
                subject_label=subject,
                difficulty_label=difficulty,
                history=history,
                anchor_message_id=state.anchor_message_id,
            )

        return self._compiler.compile(
            decision,
            text,
            question=problem_context,
            subject_label=subject,
            difficulty_label=difficulty,
            history=(),
            anchor_message_id=None,
        )

    def _difficulty_from_grade(self) -> str | None:
        """家长填过年级 → 学段中文名；没填或代码不认识 → `None`（不给这一行）。

        年级是**确定信息**（家长在配置页面里填的），所以这里可以放心用它兜底；
        而"从问题难度猜学段"不是这一版的事。
        """
        if self._student_grade is None:
            return None
        band = _STUDENT_GRADE_DIFFICULTY.get(self._student_grade)
        return difficulty_label(band) if band else None

    @staticmethod
    def _problem_for(
        history: tuple[ConversationTurn, ...],
        anchor_message_id: int | None,
        problem_context: str | None,
    ) -> str | None:
        """本轮的题面：调用方给了就用它，否则退回"锚点那条消息"。

        错题分析必须走前者——它的题面（题干 + 学生步骤 + 疑似错误步骤）
        根本不在对话历史里，翻历史只会翻到学生的一句"我不会"。
        """
        if problem_context is not None:
            return problem_context
        return _problem_text(history, anchor_message_id)

    # ------------------------------------------------------------ 内部：落库

    @staticmethod
    def _metadata_for(prepared: PreparedTurn) -> MessageMetadata:
        decision = prepared.decision
        return MessageMetadata(
            question_type=prepared.debug.question_type,
            teaching_strategy=decision.strategy.name,
            hint_level=(
                None if decision.hint_level is None else decision.hint_level.level
            ),
            allow_final_answer=decision.allow_final_answer,
        )

    @staticmethod
    def _next_state_status(
        continues: bool, transition: TeachingTransition | None
    ) -> str:
        """这一轮写完之后的教学状态名（开新题恒为 ACTIVE）。"""
        if not continues or transition is None:
            return TeachingStateStatus.ACTIVE.value
        return transition.status.value

    def _state_write_for(self, prepared: PreparedTurn) -> TeachingStateWrite:
        """把这一轮的结果翻译成要写进 `teaching_states` 的那一行。"""
        decision = prepared.decision
        hint_level = (
            None if decision.hint_level is None else decision.hint_level.level
        )

        if prepared.is_new_question:
            # 开新题：锚定**本回合的提问**（anchor=None 由数据层解释成这一条）。
            return TeachingStateWrite(
                status=TeachingStateStatus.ACTIVE.value,
                strategy=decision.strategy.name,
                anchor_message_id=None,
                hint_level=hint_level,
            )

        transition = prepared.transition
        state = prepared.state
        if transition is None or state is None:  # pragma: no cover - 与 continues 同步
            return TeachingStateWrite(
                status=TeachingStateStatus.ACTIVE.value,
                strategy=decision.strategy.name,
                anchor_message_id=None,
                hint_level=hint_level,
            )

        return TeachingStateWrite(
            status=transition.status.value,
            strategy=decision.strategy.name,
            # 追问保持原锚点：这道题的"起点"没有变。
            anchor_message_id=state.anchor_message_id,
            hint_level=hint_level,
            failed_attempts=transition.failed_attempts,
            stuck_count=transition.stuck_count,
            last_evaluation=(
                prepared.evaluation.name if prepared.evaluation is not None else None
            ),
        )


def _problem_text(
    history: tuple[ConversationTurn, ...], anchor_message_id: int | None
) -> str | None:
    """取锚点那条用户消息的正文——它就是"这道题的题面"。

    找不到（锚点为 None、或那条消息不在读到的历史里）就返回 `None`，
    编译器会照常工作（只是没有题面兜底）。
    """
    if anchor_message_id is None:
        return None
    for turn in history:
        if turn.message_id == anchor_message_id and turn.role == ROLE_USER:
            return turn.content
    return None


def build_chat_orchestrator(
    *,
    repository: Repository,
    client: LLMClient,
    classifier: QuestionClassifier,
    recorder: LearningEventRecorder | None = None,
    debug: bool = False,
    strictness: TeachingStrictness | None = None,
    student_grade: str | None = None,
) -> ChatOrchestrator:
    """按默认实现装配编排层。

    三个"可能调模型"的组件（回合判定、学生回答评估、以及路由后面的生成）
    共用同一个客户端实例，所以测试里换掉 `get_llm_client` 这一个依赖，
    整条链就全是假实现。

    `strictness` / `student_grade`（V1.0）来自家长配置，都是**可选**的：
    不传就是 V0.9 的行为（标准节奏、不补学段），所以直接构造编排器的老测试
    一个都不用改。
    """
    return ChatOrchestrator(
        repository=repository,
        classifier=classifier,
        state_service=build_teaching_state_service(repository, client),
        evaluator=build_student_response_evaluator(client),
        compiler=TeachingPromptCompiler(),
        state_machine=TeachingStateMachine(),
        recorder=recorder,
        debug=debug,
        strictness=strictness,
        student_grade=student_grade,
    )


def get_chat_orchestrator(
    repository: Repository = Depends(get_repository),
    client: LLMClient = Depends(get_llm_client),
    classifier: QuestionClassifier = Depends(get_question_classifier),
    settings: Any = Depends(get_app_settings),
    runtime: Any = Depends(get_runtime_settings),
) -> ChatOrchestrator:
    """FastAPI 依赖：每个请求装配一个编排器。

    只依赖既有的几个依赖（数据仓库 / 模型客户端 / 分类器 / 配置），
    所以测试里覆盖它们就能把整条链换成假实现。V0.9 起顺带注入学习画像
    写入器——画像与教学链路共用同一个仓库，不额外引入依赖。

    V1.0 再顺带注入家长的两项配置（教学严格程度、年级）。**编排层是它们
    进入教学链路的唯一入口**：路由不认识这两项，教学包也不读配置。
    """
    return build_chat_orchestrator(
        repository=repository,
        client=client,
        classifier=classifier,
        recorder=LearningEventRecorder(repository),
        debug=bool(getattr(settings, "teaching_debug", False)),
        strictness=runtime.strictness_member,
        student_grade=runtime.student_grade,
    )
