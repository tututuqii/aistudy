"""聊天编排层自动测试（V0.6.6）。

编排层（`app.orchestration`）是**唯一**同时认识分类器与教学引擎的地方，
普通与流式聊天共用它的 `prepare()` / `save()`——"怎么教"因此只有一份实现。

本文件的行为断言全部用**假**分类器 / 假判定器 / 假评估器 + **真实**数据层、
真实选择器、真实状态机、真实编译器拼出来，不依赖真实模型、网络或 API Key：

```text
新题     → 分类 → 选择器 → 编译（不带旧题历史）
接着这道题 → 评估 → 状态机推进 → 编译（带本题历史 + 题面兜底）
```

其中三条是接入之后最容易悄悄走偏的，单独钉死：

- 学生**过早**要答案（`failed_attempts < 2`）时不许给 L6；
- 没带 `session_id` 的问答**一条都不写**；
- 消息元数据与教学状态**在同一个事务**里落库。

另外还有一条源码级守卫：分类器与教学引擎只能在编排层相遇。
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from app.classifier.base import QuestionClassifier
from app.classifier.models import SOURCE_RULE, QuestionClassification, build_classification
from app.classifier.taxonomy import (
    DIFFICULTY_UNKNOWN,
    QUESTION_TYPE_OTHER,
    QUESTION_TYPE_PROBLEM_SOLVING,
    SUBJECT_MATH,
)
from app.db.repository import Repository, SessionRecord
from app.orchestration import ChatOrchestrator, PreparedTurn, build_chat_orchestrator
from app.teaching.compiler import TeachingPromptCompiler
from app.teaching.errors import EmptyTurnMessageError
from app.teaching.evaluation import StudentResponseEvaluator
from app.teaching.relation import TurnRelationClassifier
from app.teaching.service import TeachingStateService
from app.teaching.state_machine import TeachingStateMachine
from app.teaching.taxonomy import (
    HintLevel,
    StudentResponseStatus,
    TeachingStateStatus,
    TurnRelation,
)

APP_ROOT = Path(__file__).resolve().parents[1] / "app"

#: 只匹配 **import 语句**里的模块名（注释/文档里提到不算）
_IMPORT_FROM_RE = re.compile(r"^\s*from\s+(app\.[\w.]+)\s+import\b", re.MULTILINE)
_IMPORT_RE = re.compile(r"^\s*import\s+(app\.[\w.]+)", re.MULTILINE)

PROBLEM = "3x+5=20 怎么做"


# ------------------------------------------------------------- 假组件


class FakeClassifier(QuestionClassifier):
    """固定返回一份分类结果；也可以让它抛错，验证降级路径。"""

    name = "fake-classifier"

    def __init__(
        self,
        classification: QuestionClassification | None = None,
        *,
        error: BaseException | None = None,
    ) -> None:
        self._classification = classification or _math_problem_solving()
        self._error = error
        self.seen: list[str] = []

    async def classify(self, question: str) -> QuestionClassification:
        self.seen.append(question)
        if self._error is not None:
            raise self._error
        return self._classification


class FakeRelationClassifier(TurnRelationClassifier):
    """固定返回一种回合关系（规则判定器的替身）。"""

    name = "fake-relation"

    def __init__(self, relation: TurnRelation | None) -> None:
        self._relation = relation
        self.seen: list[str] = []

    async def classify(self, message: str) -> TurnRelation | None:
        self.seen.append(message)
        return self._relation


class ScriptedEvaluator(StudentResponseEvaluator):
    """按脚本给出学生对错；`status` 可以在用例中途改（模拟学生换了一种反应）。"""

    name = "scripted-evaluator"

    def __init__(
        self, status: StudentResponseStatus | None, *, error: BaseException | None = None
    ) -> None:
        self.status = status
        self._error = error
        self.seen: list[tuple[str, str | None]] = []

    async def evaluate(
        self, message: str, *, question: str | None = None
    ) -> StudentResponseStatus | None:
        self.seen.append((message, question))
        if self._error is not None:
            raise self._error
        return self.status


def _math_problem_solving() -> QuestionClassification:
    """一份"数学解题题"的规则分类结果（确定性，不经过模型）。"""
    return build_classification(
        subject=SUBJECT_MATH,
        question_type=QUESTION_TYPE_PROBLEM_SOLVING,
        difficulty=DIFFICULTY_UNKNOWN,
        source=SOURCE_RULE,
        confidence=0.9,
        matched="数学&r-type-problem-solving",
        origin="tests",
    )


def _fallback_classification() -> QuestionClassification:
    """一份"没判出来"的兜底结果。"""
    return build_classification(
        subject="general",
        question_type=QUESTION_TYPE_OTHER,
        difficulty=DIFFICULTY_UNKNOWN,
        source="fallback",
        confidence=0.0,
        matched="",
        fallback_reason="测试用兜底",
        origin="tests",
    )


def make_orchestrator(
    repository: Repository,
    *,
    classification: QuestionClassification | None = None,
    classifier_error: BaseException | None = None,
    relation: TurnRelation | None = TurnRelation.NEW_QUESTION,
    evaluation: StudentResponseStatus | None = None,
    evaluator_error: BaseException | None = None,
    debug: bool = False,
) -> tuple[ChatOrchestrator, FakeClassifier, ScriptedEvaluator]:
    """按测试需要拼一个编排器，并把它内部的两个假组件一起返回（便于中途改脚本）。"""
    classifier = FakeClassifier(classification, error=classifier_error)
    evaluator = ScriptedEvaluator(evaluation, error=evaluator_error)
    orchestrator = ChatOrchestrator(
        repository=repository,
        classifier=classifier,
        state_service=TeachingStateService(
            repository, FakeRelationClassifier(relation)
        ),
        evaluator=evaluator,
        compiler=TeachingPromptCompiler(),
        state_machine=TeachingStateMachine(),
        debug=debug,
    )
    return orchestrator, classifier, evaluator


def new_session(repository: Repository) -> SessionRecord:
    return repository.create_session(student_id="stu-orchestration", subject="math")


def prepare(
    orchestrator: ChatOrchestrator, message: str, session: SessionRecord | None
) -> PreparedTurn:
    return asyncio.run(orchestrator.prepare(message, session=session))


def save(orchestrator: ChatOrchestrator, prepared: PreparedTurn, answer: str = "好的") -> None:
    asyncio.run(
        orchestrator.save(prepared, answer=answer, provider="local", request_id="rid")
    )


# ------------------------------------------------------------- 开新题


def test_new_question_goes_through_the_classifier(repository: Repository) -> None:
    """开新题：分类 → 选择器 → 决策。策略来自问题类型，不来自模型。"""
    orchestrator, classifier, evaluator = make_orchestrator(repository)
    session = new_session(repository)

    prepared = prepare(orchestrator, PROBLEM, session)

    assert classifier.seen == [PROBLEM], "新题必须经过分类器"
    assert prepared.is_new_question is True
    assert prepared.relation is TurnRelation.NEW_QUESTION
    assert prepared.debug.question_type == QUESTION_TYPE_PROBLEM_SOLVING
    assert prepared.decision.strategy.name == "GUIDED_PROBLEM_SOLVING"
    assert prepared.decision.hint_level is HintLevel.L1_DIRECTION
    assert prepared.decision.allow_final_answer is False
    assert evaluator.seen == [], "开新题没有「学生这一句答得怎么样」可评估"


def test_new_question_does_not_carry_the_previous_problem(
    repository: Repository,
) -> None:
    """上一道题的对话不进这一道题的 Prompt（开新题带空历史）。"""
    orchestrator, _, _ = make_orchestrator(repository)
    session = new_session(repository)
    save(orchestrator, prepare(orchestrator, "1+1=?", session), answer="等于 2")

    prepared = prepare(orchestrator, PROBLEM, session)

    assert prepared.compiled.history_turns == ()
    assert "1+1=?" not in prepared.user_message
    assert "等于 2" not in prepared.user_message
    assert PROBLEM in prepared.user_message


def test_prompt_is_split_into_system_and_user_roles(repository: Repository) -> None:
    """教学指令进 system 角色，学生的话只能出现在 user 角色里。"""
    orchestrator, _, _ = make_orchestrator(repository)
    session = new_session(repository)

    prepared = prepare(orchestrator, PROBLEM, session)

    assert "本回合教学要求" in prepared.system_prompt
    assert PROBLEM not in prepared.system_prompt, "学生的话不该进 system 角色"
    assert PROBLEM in prepared.user_message
    assert "本回合教学要求" not in prepared.user_message


# ------------------------------------------------------------- 接着这道题


def test_follow_up_runs_the_state_machine_without_reclassifying(
    repository: Repository,
) -> None:
    """追问沿用当前策略、由状态机推进提示等级，**不重新分类**。"""
    orchestrator, classifier, evaluator = make_orchestrator(
        repository, relation=TurnRelation.FOLLOW_UP, evaluation=StudentResponseStatus.STUCK
    )
    session = new_session(repository)
    save(orchestrator, prepare(orchestrator, PROBLEM, session))

    prepared = prepare(orchestrator, "不知道", session)

    assert prepared.is_new_question is False
    assert classifier.seen == [PROBLEM], "追问不该再分一次类"
    assert evaluator.seen and evaluator.seen[-1][0] == "不知道"
    assert evaluator.seen[-1][1] == PROBLEM, "评估要拿到题面才判得出对错"
    # L1 沿链升一级 → L2
    assert prepared.decision.hint_level is HintLevel.L2_KNOWLEDGE
    assert prepared.decision.reason_code == "stuck_escalated"


def test_control_relation_is_treated_as_continuing(repository: Repository) -> None:
    """「直接告诉我答案」也是"对当前这道题说的话"，走同一条继续路径。"""
    orchestrator, _, _ = make_orchestrator(
        repository,
        relation=TurnRelation.CONTROL,
        evaluation=StudentResponseStatus.REQUEST_ANSWER,
    )
    session = new_session(repository)
    save(orchestrator, prepare(orchestrator, PROBLEM, session))

    prepared = prepare(orchestrator, "直接告诉我答案", session)

    assert prepared.is_new_question is False
    assert prepared.debug.relation == "CONTROL"


def test_follow_up_history_contains_the_current_problem(repository: Repository) -> None:
    """追问时带上本题历史：模型要看得到这道题讲到哪了。"""
    orchestrator, _, _ = make_orchestrator(
        repository, relation=TurnRelation.FOLLOW_UP, evaluation=StudentResponseStatus.STUCK
    )
    session = new_session(repository)
    save(orchestrator, prepare(orchestrator, PROBLEM, session), answer="先移项试试")

    prepared = prepare(orchestrator, "还是不会", session)

    assert prepared.compiled.history_turns, "追问必须带本题历史"
    assert "先移项试试" in prepared.user_message
    assert "还是不会" in prepared.user_message


# ------------------------------------------------------------- 答案权限


def test_early_answer_request_is_deferred(repository: Repository) -> None:
    """刚开题就要答案（`failed_attempts=0`）→ 只加帮助，不放开最终答案。"""
    orchestrator, _, _ = make_orchestrator(
        repository,
        relation=TurnRelation.CONTROL,
        evaluation=StudentResponseStatus.REQUEST_ANSWER,
    )
    session = new_session(repository)
    save(orchestrator, prepare(orchestrator, PROBLEM, session))

    prepared = prepare(orchestrator, "直接告诉我答案", session)

    assert prepared.decision.allow_final_answer is False
    assert prepared.decision.reason_code == "request_answer_deferred"
    assert prepared.decision.hint_level is not HintLevel.L6_FULL_SOLUTION


def test_answer_is_granted_after_two_failed_attempts(repository: Repository) -> None:
    """真的尝试并失败过两次之后，再要答案才给完整讲解。"""
    orchestrator, _, evaluator = make_orchestrator(
        repository,
        relation=TurnRelation.FOLLOW_UP,
        evaluation=StudentResponseStatus.REQUEST_ANSWER,
    )
    session = new_session(repository)
    save(orchestrator, prepare(orchestrator, PROBLEM, session))

    # 累积到 2 次失败（INCORRECT 计入 failed_attempts）
    evaluator.status = StudentResponseStatus.INCORRECT
    for index in range(2):
        save(orchestrator, prepare(orchestrator, f"我算是 {index}", session))

    evaluator.status = StudentResponseStatus.REQUEST_ANSWER
    prepared = prepare(orchestrator, "直接告诉我答案", session)

    assert prepared.decision.allow_final_answer is True
    assert prepared.decision.reason_code == "request_answer_granted"
    assert prepared.decision.hint_level is HintLevel.L6_FULL_SOLUTION


# ------------------------------------------------------------- 落库


def test_save_writes_the_turn_and_the_teaching_state(repository: Repository) -> None:
    """一次 `save()` 同时写两条消息与教学状态，元数据两行一致。"""
    orchestrator, _, _ = make_orchestrator(repository)
    session = new_session(repository)

    save(orchestrator, prepare(orchestrator, PROBLEM, session), answer="先移项")

    messages = repository.list_messages(session.id)
    assert [(m.role, m.content) for m in messages] == [
        ("user", PROBLEM),
        ("assistant", "先移项"),
    ]
    assert messages[0].question_type == messages[1].question_type == "problem_solving"
    assert messages[0].teaching_strategy == "GUIDED_PROBLEM_SOLVING"
    assert messages[0].hint_level == HintLevel.L1_DIRECTION.level
    assert messages[0].allow_final_answer is False

    state = repository.get_active_teaching_state(session.id)
    assert state is not None
    assert state.status == TeachingStateStatus.ACTIVE.value
    assert state.strategy == "GUIDED_PROBLEM_SOLVING"
    assert state.anchor_message_id == messages[0].id, "新题锚定本回合的提问"
    assert state.hint_level == HintLevel.L1_DIRECTION.level


def test_follow_up_save_keeps_the_anchor_and_advances_the_hint(
    repository: Repository,
) -> None:
    """追问落库后锚点不变、提示等级前进、失败计数写进状态。"""
    orchestrator, _, _ = make_orchestrator(
        repository, relation=TurnRelation.FOLLOW_UP, evaluation=StudentResponseStatus.INCORRECT
    )
    session = new_session(repository)
    save(orchestrator, prepare(orchestrator, PROBLEM, session))
    first_anchor = repository.get_active_teaching_state(session.id).anchor_message_id  # type: ignore[union-attr]

    save(orchestrator, prepare(orchestrator, "我算错了", session))

    state = repository.get_active_teaching_state(session.id)
    assert state is not None
    assert state.anchor_message_id == first_anchor, "继续这道题，起点不变"
    assert state.hint_level == HintLevel.L4_CHECK_STEP.level, "学生给出了步骤 → 检查步骤"
    assert state.failed_attempts == 1
    assert state.last_evaluation == "INCORRECT"


def test_follow_up_rounds_have_no_question_type(repository: Repository) -> None:
    """追问轮的元数据里 `question_type` 是 `None`——**这是有意的**。

    追问不重新分类（学生说的是"不知道"，不是一道新题），所以"这一句是什么类型"
    本来就没有答案。硬塞一个类型（比如把「不知道」判成 `other`）反而会让记录
    看起来像"这道题的类型变了"。类型留在**开题那一轮**，策略字段与锚点都不变，
    信息一点没丢。
    """
    orchestrator, _, _ = make_orchestrator(
        repository, relation=TurnRelation.FOLLOW_UP, evaluation=StudentResponseStatus.STUCK
    )
    session = new_session(repository)
    save(orchestrator, prepare(orchestrator, PROBLEM, session))
    save(orchestrator, prepare(orchestrator, "不知道", session))

    messages = repository.list_messages(session.id)
    assert messages[0].question_type == "problem_solving", "类型留在开题那一轮"
    assert messages[2].question_type is None, "追问轮不编一个类型出来"
    assert messages[2].teaching_strategy == "GUIDED_PROBLEM_SOLVING", "策略照旧"
    assert messages[2].hint_level == HintLevel.L2_KNOWLEDGE.level, "等级照常推进"


def test_save_without_a_session_writes_nothing(repository: Repository) -> None:
    """没带 session_id 的问答照常决策、照常编译，但一条都不落库。"""
    orchestrator, classifier, _ = make_orchestrator(repository)

    prepared = prepare(orchestrator, PROBLEM, None)

    assert prepared.session is None
    assert prepared.system_prompt and prepared.user_message
    assert classifier.seen == [PROBLEM], "没有 Session 也照样分类"

    save(orchestrator, prepared)

    assert repository.database.describe()["tables"]["messages"] == 0  # type: ignore[index]
    assert repository.database.describe()["tables"]["teaching_states"] == 0  # type: ignore[index]


def test_zero_length_question_is_not_written(repository: Repository) -> None:
    """`prepare()` 拿到空白消息时抛错；数据层仍拒绝空白（0 条不保存）。"""
    orchestrator, _, _ = make_orchestrator(repository)
    session = new_session(repository)

    with pytest.raises(EmptyTurnMessageError):
        prepare(orchestrator, "   ", session)

    assert repository.count_messages(session.id) == 0


# ------------------------------------------------------------- 降级


def test_classifier_failure_degrades_to_a_safe_decision(
    repository: Repository,
) -> None:
    """分类器炸了也不能把问答带崩：退成 general/other → GENERAL。"""
    orchestrator, _, _ = make_orchestrator(
        repository, classifier_error=RuntimeError("分类器内部故障")
    )
    session = new_session(repository)

    prepared = prepare(orchestrator, PROBLEM, session)

    assert prepared.debug.question_type == QUESTION_TYPE_OTHER
    assert prepared.debug.classification_source == "fallback"
    assert prepared.decision.strategy.name == "GENERAL"
    assert prepared.decision.allow_final_answer is True


def test_evaluator_failure_is_treated_as_unavailable(repository: Repository) -> None:
    """评估器炸了 → 当作"判不出"，状态机什么都不改，提示等级停在原地。"""
    orchestrator, _, _ = make_orchestrator(
        repository,
        relation=TurnRelation.FOLLOW_UP,
        evaluator_error=RuntimeError("评估器内部故障"),
    )
    session = new_session(repository)
    save(orchestrator, prepare(orchestrator, PROBLEM, session))

    prepared = prepare(orchestrator, "不知道", session)

    assert prepared.evaluation is None
    assert prepared.decision.hint_level is HintLevel.L1_DIRECTION, "判不出就不乱升级"
    assert prepared.decision.reason_code == "evaluation_unavailable"


def test_cancellation_is_never_swallowed(repository: Repository) -> None:
    """`CancelledError` 必须原样上抛——降级只兜"普通异常"。"""
    orchestrator, _, _ = make_orchestrator(
        repository, classifier_error=asyncio.CancelledError()
    )
    session = new_session(repository)

    with pytest.raises(asyncio.CancelledError):
        prepare(orchestrator, PROBLEM, session)


# ------------------------------------------------------------- 调试元数据


def test_debug_metadata_carries_labels_and_is_off_by_default(
    repository: Repository,
) -> None:
    """调试元数据默认不外发；打开时带上中文名，方便对着验收单核对。"""
    quiet, _, _ = make_orchestrator(repository)
    loud, _, _ = make_orchestrator(repository, debug=True)
    session = new_session(repository)

    plain = prepare(quiet, PROBLEM, session)
    loud_prepared = prepare(loud, PROBLEM, session)

    assert quiet.debug is False
    assert loud.debug is True
    # 开关只影响"要不要外发"，不影响决策本身
    assert loud_prepared.decision == plain.decision
    assert loud_prepared.system_prompt == plain.system_prompt

    payload = loud_prepared.debug.to_dict()
    assert payload["strategy"] == "GUIDED_PROBLEM_SOLVING"
    assert payload["strategy_label"] == "引导解题"
    assert payload["hint_level_label"] == "方向提示"
    assert payload["reason_code"] == "question_type:problem_solving"
    assert payload["is_new_question"] is True
    assert payload["history_turns"] == 0
    assert payload["state_status"] == "ACTIVE"


def test_teaching_debug_config_flows_into_the_orchestrator(repository: Repository) -> None:
    """`TEACHING_DEBUG` 由配置决定：这里用装配函数验证开关确实传进去了。"""

    class _Client:
        provider = "local"
        model_name = "fake"

        async def chat(self, message: str, *, options: object = None) -> Any:  # pragma: no cover
            raise AssertionError("本用例不该真的生成")

        def astream(  # pragma: no cover
            self, message: str, *, options: object = None
        ) -> AsyncIterator[Any]:
            raise AssertionError("本用例不该真的生成")

        async def aclose(self) -> None:  # pragma: no cover
            return None

    on = build_chat_orchestrator(
        repository=repository, client=_Client(), classifier=FakeClassifier(), debug=True
    )
    off = build_chat_orchestrator(
        repository=repository, client=_Client(), classifier=FakeClassifier(), debug=False
    )

    assert on.debug is True
    assert off.debug is False


# ------------------------------------------------------------- 源码级守卫


def test_prepare_never_calls_the_generation_model(repository: Repository) -> None:
    """`prepare()` 只做决策与编译，绝不发起生成（生成是路由层的事）。"""

    class _Client:
        provider = "local"
        model_name = "fake"

        def __init__(self) -> None:
            self.streamed: list[str] = []

        async def chat(self, message: str, *, options: object = None) -> Any:  # pragma: no cover
            raise AssertionError("prepare() 不该调用 chat()")

        def astream(self, message: str, *, options: object = None) -> AsyncIterator[Any]:
            self.streamed.append(message)
            raise AssertionError("prepare() 不该开始流式生成")

        async def aclose(self) -> None:  # pragma: no cover
            return None

    client = _Client()
    orchestrator = build_chat_orchestrator(
        repository=repository, client=client, classifier=FakeClassifier()
    )
    session = new_session(repository)

    prepared = prepare(orchestrator, PROBLEM, session)

    assert client.streamed == []
    assert prepared.user_message


def test_orchestration_is_the_only_bridge_between_classifier_and_teaching() -> None:
    """分类器与教学引擎只能在编排层相遇（其它模块一律不许同时 import 两者）。

    接入教学引擎时最容易走的偏路是"在别处也拼一套"——比如让某个路由同时
    import 分类器与教学包，于是教法有了第二份实现。这条守卫把"桥"钉在
    `app/orchestration` 一处。

    只看 **import 语句**：文档里提到彼此的名字（比如编译器注释里说"不依赖
    分类器的词表"）不算桥。
    """
    bridges: list[str] = []
    for path in sorted(APP_ROOT.rglob("*.py")):
        modules = set(_IMPORT_FROM_RE.findall(path.read_text(encoding="utf-8")))
        modules |= set(_IMPORT_RE.findall(path.read_text(encoding="utf-8")))
        uses_classifier = any(m.startswith("app.classifier") for m in modules)
        uses_teaching = any(m.startswith("app.teaching") for m in modules)
        if uses_classifier and uses_teaching:
            bridges.append(path.relative_to(APP_ROOT).as_posix())

    assert bridges, "编排层必须确实同时用到分类器与教学引擎"
    offenders = [name for name in bridges if not name.startswith("orchestration/")]
    assert offenders == [], f"只有编排层可以同时引用两者，多出来的是：{offenders}"


def test_orchestration_package_is_reachable_from_its_public_surface() -> None:
    """编排层对外只暴露五个名字（路由不必认识内部类型）。"""
    import app.orchestration as orchestration

    assert set(orchestration.__all__) == {
        "ChatOrchestrator",
        "PreparedTurn",
        "TeachingDebug",
        "build_chat_orchestrator",
        "get_chat_orchestrator",
    }
