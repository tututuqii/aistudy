"""`TeachingEngine` 接口（`app/teaching/base.py`）的契约与边界。

测三件事：

1. 接口本身是"抽象契约"——不能被直接实例化，实现必须提供 `decide`；
2. **边界**：教学引擎还没接进生成流程（接入是 V0.6.6 的事）。聊天与分类路由、
   应用入口都不引用它；它为教学状态开的口子只有 `app/api/teaching.py` 一个文件。
   这些都是源码级守卫，和 V0.5 守"分类器不改变回答策略"是同一个思路；
3. 公开表面（`app.teaching.__all__`）完整、自洽。
"""

from __future__ import annotations

import asyncio
import inspect
import re
from pathlib import Path

import pytest

import app as app_package
from app.teaching import (
    ALLOWED_HINT_LEVELS,
    ANSWER_FORBIDDEN_CLAUSE,
    FAILED_ATTEMPT_STATUSES,
    FINAL_ANSWER_HINT_LEVEL,
    HINT_ESCALATION_CHAIN,
    HINT_LEVEL_DIRECTIVES,
    HINT_LEVELS,
    INACTIVE_TEACHING_STATUSES,
    MAX_HINT_LEVEL,
    MAX_HISTORY_TURNS,
    MIN_HINT_LEVEL,
    REQUEST_ANSWER_FAILED_ATTEMPTS_THRESHOLD,
    STEP_CHECK_HINT_LEVEL,
    STRATEGIES,
    STRATEGY_DIRECTIVES,
    STUDENT_RESPONSE_STATUSES,
    SYSTEM_RULES,
    TEACHING_STATUSES,
    TURN_RELATIONS,
    CompiledTeachingPrompt,
    ConversationTurn,
    HintLevel,
    StudentResponseStatus,
    TeachingDecision,
    TeachingEngine,
    TeachingPromptCompiler,
    TeachingStateMachine,
    TeachingStateStatus,
    TeachingStrategy,
    TurnRelation,
    build_conversation_turn,
    build_decision,
    build_state,
    hint_levels_allowed_for,
    is_hint_level_allowed,
)
from app.teaching import base as teaching_base

APP_ROOT = Path(app_package.__file__).resolve().parent
TEACHING_ROOT = Path(teaching_base.__file__).resolve().parent


class _FakeEngine(TeachingEngine):
    """最小可用实现：只为验证接口能被正确实现。"""

    name = "fake"

    async def decide(
        self, question: str, *, question_type: str | None = None
    ) -> TeachingDecision:
        return build_decision(
            strategy=TeachingStrategy.GENERAL,
            hint_level=None,
            allow_final_answer=False,
            reason_code="fake_engine",
        )


class _IncompleteEngine(TeachingEngine):
    """没有实现 decide 的子类。"""


# ---------------------------------------------------------------- 抽象契约


def test_engine_cannot_be_instantiated_directly() -> None:
    with pytest.raises(TypeError):
        TeachingEngine()  # type: ignore[abstract]


def test_subclass_without_decide_cannot_be_instantiated() -> None:
    with pytest.raises(TypeError):
        _IncompleteEngine()  # type: ignore[abstract]


def test_decide_is_an_abstract_coroutine_function() -> None:
    assert getattr(TeachingEngine.decide, "__isabstractmethod__", False) is True
    assert inspect.iscoroutinefunction(TeachingEngine.decide) is True


def test_decide_signature_is_stable() -> None:
    """签名是契约的一部分：改动它必须是一次有意识的决定。"""
    parameters = inspect.signature(TeachingEngine.decide).parameters
    assert list(parameters) == ["self", "question", "question_type"]
    assert parameters["question"].default is inspect.Parameter.empty
    assert parameters["question_type"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["question_type"].default is None


def test_default_engine_name_is_unknown() -> None:
    assert TeachingEngine.name == "unknown"


def test_implementation_can_be_injected_and_returns_a_contract_object() -> None:
    engine = _FakeEngine()
    assert engine.name == "fake"
    decision = asyncio.run(engine.decide("你好"))
    assert isinstance(decision, TeachingDecision)
    assert decision.to_dict() == {
        "strategy": "GENERAL",
        "hint_level": None,
        "allow_final_answer": False,
        "reason_code": "fake_engine",
    }


def test_implementation_receives_the_question_type() -> None:
    """入参要能传下去，否则后续版本没法按问题类型决策。"""

    class _EchoEngine(TeachingEngine):
        seen: str | None = "unset"

        async def decide(
            self, question: str, *, question_type: str | None = None
        ) -> TeachingDecision:
            type(self).seen = question_type
            return build_decision(
                strategy=TeachingStrategy.GENERAL,
                hint_level=None,
                allow_final_answer=False,
                reason_code="echo",
            )

    asyncio.run(_EchoEngine().decide("3x+5=20 怎么做", question_type="problem_solving"))
    assert _EchoEngine.seen == "problem_solving"


# ---------------------------------------------------------------- 边界守卫


def _read(relative_path: str) -> str:
    return (APP_ROOT / relative_path).read_text(encoding="utf-8")


@pytest.mark.parametrize("relative_path", ["api/chat.py", "api/classify.py", "main.py"])
def test_chat_layer_does_not_reference_the_teaching_package(relative_path: str) -> None:
    """聊天路由、分类路由与应用入口都不得引用教学包的**任何类型**。

    V0.6.6 把教学引擎接进了生成流程，但接法是**加了一层编排**：
    `app/api/chat.py` 只认识 `app.orchestration` 的 `ChatOrchestrator` /
    `PreparedTurn`，教学包的类型名一个都不出现在聊天路由里。于是这条守卫
    在接入之后**仍然成立**，而且比以前更有意义——它守的是"教法只有一份实现，
    路由不能自己拿教学类型拼一套"。V0.6.3 开的那个口子仍在
    `app/api/teaching.py`（教学状态自己的路由），入口只 `include_router` 它。
    """
    text = _read(relative_path)
    for token in (
        "app.teaching",
        "TeachingDecision",
        "TeachingEngine",
        "TeachingState",
        "TeachingStateMachine",
        "StudentResponseEvaluator",
        "StudentResponseStatus",
        "TeachingPromptCompiler",
        "CompiledTeachingPrompt",
        "SYSTEM_RULES",
        "build_decision",
        "build_state",
        "build_student_response_evaluator",
    ):
        assert token not in text, f"{relative_path} 不该出现 {token}"


def test_only_the_teaching_router_references_the_teaching_package() -> None:
    """`app/api/` 下只有一个文件可以碰教学包：教学状态自己的路由。

    V0.6.6 接入后聊天路由仍然不碰教学包——它走 `app.orchestration`。
    这里顺手把"桥接走对地方"一起钉住：`api/chat.py` 必须**确实**引用了编排层，
    否则上面那条守卫会因为"根本没接"而空过。
    """
    api_root = APP_ROOT / "api"
    offenders = [
        path.name
        for path in sorted(api_root.glob("*.py"))
        if path.name != "teaching.py"
        and "app.teaching" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []
    assert "app.teaching" in (api_root / "teaching.py").read_text(encoding="utf-8")

    chat_text = (api_root / "chat.py").read_text(encoding="utf-8")
    assert "from app.orchestration import" in chat_text
    assert "app.classifier" not in chat_text


@pytest.mark.parametrize("relative_path", ["llm/base.py", "llm/local.py", "llm/provider.py"])
def test_llm_layer_does_not_reference_the_teaching_package(relative_path: str) -> None:
    """契约版本不碰模型调用层（也没有任何模型调用）。"""
    text = _read(relative_path)
    assert "app.teaching" not in text


#: 教学包**只允许**依赖这些外层模块（V0.6.3 起）。
#:
#: 白名单而不是黑名单：V0.6.3 要给教学状态落库（`app.db.repository`）、
#: 要能调可替换的模型接口（`app.llm.base` / `app.llm.errors`），
#: 边界因此比 V0.6.1 宽了；但"宽了多少"必须一条条写明——
#: 于是"想新加一个依赖"就得先改这张表，而不是悄悄多一行 import。
#: 具体客户端（`app.llm.local`）与依赖装配（`app.llm.provider`）、
#: 数据层的连接与 DDL（`app.db.database` / `app.db.schema`）都不在其中。
_ALLOWED_TEACHING_DEPENDENCIES = frozenset(
    {
        "app.core.errors",
        "app.core.logging",
        "app.db.repository",
        "app.llm.base",
        "app.llm.errors",
    }
)

_IMPORT_FROM_RE = re.compile(r"^\s*from\s+([\w.]+)\s+import\b", re.MULTILINE)
_IMPORT_RE = re.compile(r"^\s*import\s+([\w.]+)", re.MULTILINE)


def test_teaching_package_only_depends_on_allowed_modules() -> None:
    """教学包的外部依赖必须一条条写明；多一条就失败。"""
    offenders: list[str] = []
    for path in TEACHING_ROOT.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        modules = set(_IMPORT_FROM_RE.findall(text)) | set(_IMPORT_RE.findall(text))
        for module in sorted(modules):
            if not module.startswith("app.") or module.startswith("app.teaching"):
                continue
            if module not in _ALLOWED_TEACHING_DEPENDENCIES:
                offenders.append(f"{path.name} -> {module}")
    assert offenders == []


def test_teaching_package_has_no_http_calls() -> None:
    """外部服务必须走可替换客户端接口；契约版本里更不该有任何 HTTP。"""
    for path in TEACHING_ROOT.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for token in ("httpx", "requests", "urllib", "aiohttp"):
            assert token not in text, f"{path.name} 不该直接发 HTTP（{token}）"


def test_only_the_reset_route_exposes_teaching_state(client) -> None:  # type: ignore[no-untyped-def]
    """教学相关路径只有 reset 一条：接入生成流程没有新增任何路由。

    V0.6.3 只为教学状态开了 `…/teaching/reset`；V0.6.6 把教学引擎接进聊天时，
    能力是**搭在既有聊天路由上**生效的，没有多开一个 `/api/teach` 之类的口子。
    V0.6.7 的错题分析是**另一个入口**（`/api/mistake/…`），它复用教学引擎
    但不暴露教学状态，所以教学路径的断言保持原样；整张路径面则补上它。
    V0.9 的家长后台（`/api/profile/…`）同理：读的是学习画像，不是教学状态。
    V1.0 开了家长自己的路由（`/api/admin/…`：登录、配置、备份），它们同样
    **不暴露教学状态**——教学严格程度是经编排层进状态机的，没有 HTTP 口子。
    """
    paths = set(client.get("/openapi.json").json()["paths"])
    assert paths == {
        "/api/health",
        "/api/chat",
        "/api/chat/stream",
        "/api/sessions",
        "/api/sessions/{session_id}/end",
        "/api/sessions/{session_id}/messages",
        "/api/classify",
        "/api/sessions/{session_id}/teaching/reset",
        # V0.6.7：错题分析的第二个顶层入口
        "/api/mistake/workflows",
        "/api/mistake/workflows/{workflow_id}",
        "/api/mistake/workflows/{workflow_id}/image",
        "/api/mistake/workflows/{workflow_id}/confirm",
        "/api/mistake/workflows/{workflow_id}/turns",
        "/api/mistake/workflows/{workflow_id}/abandon",
        "/api/mistake/workflows/{workflow_id}/solve",
        # V0.9 家长后台：只读学习画像（确定性统计），不暴露任何教学状态
        "/api/profile/summary",
        "/api/profile/sessions",
        "/api/profile/sessions/{session_id}/messages",
        # V1.0 家长权限 / 配置页面 / 备份（除 status 与 login 外全部要令牌）
        "/api/admin/status",
        "/api/admin/login",
        "/api/admin/logout",
        "/api/admin/password",
        "/api/admin/settings",
        "/api/admin/backups",
        "/api/admin/backups/{name}/verify",
    }
    teaching_paths = sorted(path for path in paths if "teaching" in path.lower())
    assert teaching_paths == ["/api/sessions/{session_id}/teaching/reset"]
    assert sorted(path for path in paths if "chat" in path) == [
        "/api/chat",
        "/api/chat/stream",
    ]


@pytest.mark.parametrize(
    "module_file",
    [
        "taxonomy.py",
        "models.py",
        "base.py",
        "selector.py",
        "state.py",
        "relation.py",
        "evaluation.py",
        "state_machine.py",
        "compiler.py",
        "service.py",
    ],
)
def test_core_modules_do_not_depend_on_the_web_framework(module_file: str) -> None:
    """词表、契约、接口、选择器、状态、判定器、评估器、状态机与编译器都是纯数据/纯逻辑。

    只有 `errors`（要状态码常量）与路由自己（`app/api/teaching.py`）需要
    web 框架——教学包的领域层一条 HTTP 都不认识。
    """
    assert "fastapi" not in (TEACHING_ROOT / module_file).read_text(encoding="utf-8")


# ---------------------------------------------------------------- 公开表面


def test_public_surface_is_complete() -> None:
    import app.teaching as teaching

    assert set(teaching.__all__) == {
        "ALLOWED_HINT_LEVELS",
        "ANSWER_FORBIDDEN_CLAUSE",
        "ANSWER_GRANTED_CLAUSE",
        "CONVERSATION_ROLES",
        "ENTRY_HINT_LEVEL",
        "EVALUATION_SYSTEM_PROMPT",
        "EmptyStudentResponseError",
        "EmptyTurnMessageError",
        "FAILED_ATTEMPT_STATUSES",
        "FINAL_ANSWER_HINT_LEVEL",
        "HINT_ESCALATION_CHAIN",
        "HINT_LEVELS",
        "HINT_LEVEL_DIRECTIVES",
        "HybridStudentResponseEvaluator",
        "HybridTurnRelationClassifier",
        "INACTIVE_TEACHING_STATUSES",
        "InvalidStudentResponseError",
        "InvalidTeachingPromptError",
        "InvalidTeachingStateError",
        "MAX_HINT_LEVEL",
        "MAX_HISTORY_CHARS",
        "MAX_HISTORY_TURNS",
        "MIN_HINT_LEVEL",
        "ModelAssistedStudentResponseEvaluator",
        "ModelAssistedTurnRelationClassifier",
        "QUESTION_TYPE_STRATEGY",
        "REASON_QUESTION_TYPE_PREFIX",
        "REASON_UNCLASSIFIED",
        "REQUEST_ANSWER_FAILED_ATTEMPTS_THRESHOLD",
        "ROLE_ASSISTANT",
        "ROLE_USER",
        "RuleBasedStudentResponseEvaluator",
        "RuleBasedTurnRelationClassifier",
        "STEP_CHECK_HINT_LEVEL",
        "STRATEGIES",
        "STRATEGY_DEFAULTS",
        "STRATEGY_DIRECTIVES",
        "STUDENT_CONTEXT_STRATEGIES",
        "STUDENT_RESPONSE_RULES",
        "STUDENT_RESPONSE_STATUSES",
        "StudentResponseEvaluator",
        "StudentResponseStatus",
        "SYSTEM_RULES",
        "TEACHING_STATUSES",
        "TURN_RELATIONS",
        "TURN_RELATION_RULES",
        "CompiledTeachingPrompt",
        "ConversationTurn",
        "HintLevel",
        "StrategyDefault",
        "StrategySelector",
        "TeachingDecision",
        "TeachingDirective",
        "TeachingEngine",
        "TeachingPromptCompiler",
        "TeachingState",
        "TeachingStateMachine",
        "TeachingStateService",
        "TeachingStateStatus",
        "TeachingStrategy",
        "TeachingTransition",
        "TurnRelation",
        "TurnRelationClassifier",
        "UnknownQuestionTypeError",
        "build_conversation_turn",
        "build_decision",
        "build_evaluation_prompt",
        "build_state",
        "build_student_response_evaluator",
        "build_teaching_state_service",
        "build_turn_relation_classifier",
        "hint_levels_allowed_for",
        "is_hint_level_allowed",
        "select_decision",
    }
    for name in teaching.__all__:
        assert hasattr(teaching, name)


def test_public_surface_is_usable() -> None:
    """公开表面必须自洽可用：枚举、边界、合法性表、构造入口都对得上。"""
    assert len(STRATEGIES) == 9
    assert len(HINT_LEVELS) == 7
    assert (MIN_HINT_LEVEL, MAX_HINT_LEVEL) == (0, 6)
    assert set(ALLOWED_HINT_LEVELS) == set(STRATEGIES)
    assert is_hint_level_allowed(TeachingStrategy.DIRECT, None) is True
    assert hint_levels_allowed_for(TeachingStrategy.DIRECT) == frozenset()
    decision = build_decision(
        strategy=TeachingStrategy.GUIDED_PROBLEM_SOLVING,
        hint_level=HintLevel.L1_DIRECTION,
        allow_final_answer=False,
        reason_code="guided_initial",
    )
    assert decision.strategy_label == "引导解题"
    assert decision.hint_level_number == 1

    # V0.6.3：教学状态与回合关系的词表也必须自洽
    assert [member.name for member in TEACHING_STATUSES] == [
        "IDLE",
        "ACTIVE",
        "SOLVED",
        "ABANDONED",
    ]
    assert [member.name for member in TURN_RELATIONS] == [
        "FOLLOW_UP",
        "NEW_QUESTION",
        "CONTROL",
    ]
    assert TeachingStateStatus.ACTIVE not in INACTIVE_TEACHING_STATUSES
    assert INACTIVE_TEACHING_STATUSES == {
        TeachingStateStatus.IDLE,
        TeachingStateStatus.SOLVED,
        TeachingStateStatus.ABANDONED,
    }
    state = build_state(
        session_id="ses-surface-check",
        status="ACTIVE",
        strategy="DIRECT",
        updated_at="2026-09-23T00:00:00.000+00:00",
    )
    assert state.is_active is True
    assert state.status_label == "进行中"
    assert TurnRelation.CONTROL.name == "CONTROL"

    # V0.6.4：学生回答词表、升级链与状态机也必须自洽
    assert len(STUDENT_RESPONSE_STATUSES) == 7
    assert StudentResponseStatus.REQUEST_ANSWER.name == "REQUEST_ANSWER"
    assert FAILED_ATTEMPT_STATUSES == {
        StudentResponseStatus.PARTIAL,
        StudentResponseStatus.INCORRECT,
    }
    assert set(HINT_ESCALATION_CHAIN) == set(HINT_LEVELS)
    assert HINT_ESCALATION_CHAIN[HintLevel.L3_FIRST_STEP] is HintLevel.L5_DETAILED_GUIDANCE
    assert STEP_CHECK_HINT_LEVEL is HintLevel.L4_CHECK_STEP
    assert FINAL_ANSWER_HINT_LEVEL is HintLevel.L6_FULL_SOLUTION
    assert REQUEST_ANSWER_FAILED_ATTEMPTS_THRESHOLD == 2
    transition = TeachingStateMachine().advance(
        build_state(
            session_id="ses-surface-check",
            status="ACTIVE",
            strategy="GUIDED_PROBLEM_SOLVING",
            hint_level="L1_DIRECTION",
            updated_at="2026-09-23T00:00:00.000+00:00",
        ),
        StudentResponseStatus.STUCK,
    )
    assert transition.hint_level is HintLevel.L2_KNOWLEDGE
    assert transition.status is TeachingStateStatus.ACTIVE
    assert transition.allow_final_answer is False

    # V0.6.5：Prompt 编译器的指令表与三层结构也必须自洽
    assert set(STRATEGY_DIRECTIVES) == set(STRATEGIES)
    assert set(HINT_LEVEL_DIRECTIVES) == set(HINT_LEVELS)
    assert SYSTEM_RULES.strip()
    assert MAX_HISTORY_TURNS > 0
    compiled = TeachingPromptCompiler().compile(
        transition.decision,
        "还是不会",
        subject_label="数学",
        difficulty_label="初中",
        history=(
            build_conversation_turn(message_id=1, role="user", content="3x+5=20 怎么做"),
            build_conversation_turn(message_id=2, role="assistant", content="先看两边同时减 5。"),
        ),
        anchor_message_id=1,
    )
    assert isinstance(compiled, CompiledTeachingPrompt)
    assert isinstance(compiled.history_turns[0], ConversationTurn)
    assert compiled.system_prompt == f"{SYSTEM_RULES}\n\n{compiled.instruction}"
    assert ANSWER_FORBIDDEN_CLAUSE in compiled.instruction
    assert "还是不会" in compiled.user_message
    assert compiled.strategy is TeachingStrategy.GUIDED_PROBLEM_SOLVING
    assert compiled.hint_level is HintLevel.L2_KNOWLEDGE
