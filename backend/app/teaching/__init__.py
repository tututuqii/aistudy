"""教学引擎（V0.6.1 契约 → V0.6.2 选择器 → V0.6.3 教学状态 → V0.6.4 评估与状态机
→ V0.6.5 Prompt 编译）。

职责：把「怎么教」定义成**严格、可验证的数据契约**——教学策略、提示等级、
一回合的教学决策（`TeachingDecision`）、`TeachingEngine` 接口；在此之上逐版本
补齐确定性实现：按问题类型选策略（V0.6.2）、记住"当前这道题教到哪了"并识别
"这一轮是新题还是追问"（V0.6.3）、判断"学生答得怎么样"并按固定链升级提示
等级（V0.6.4），最后把决策**翻译成说人话的教学指令**（V0.6.5）。

当前边界（重要）
----------------
已经有的：

- V0.6.1：契约（词表 / `TeachingDecision` / 合法性表 / `TeachingEngine` 接口）；
- V0.6.2：`StrategySelector`——`question_type` → 策略 → 初始决策，
  纯确定性映射，**不调用任何模型**；
- V0.6.3：`TeachingState` 契约与 `TeachingStateService`（教学状态的读写、
  `reset`、回合关系判定）、`TurnRelation` 识别（规则优先，判不出才调**可替换**的
  本地模型）。状态持久化在 SQLite 的 `teaching_states` 表，重启后仍在；
- V0.6.4：`StudentResponseStatus` 词表、`StudentResponseEvaluator`（规则优先，
  判不出才调可替换的模型）、`TeachingStateMachine`（固定升级链
  `L1→L2→L3→L5→L6`、L4 只用于检查学生步骤、REQUEST_ANSWER 按 `failed_attempts`
  门槛决定是否给 L6）。**两个组件都是纯函数式的，不读写数据库**；
- V0.6.5：`TeachingPromptCompiler`——把 `TeachingDecision` 编译成三层 Prompt
  （永久系统规则 / 当前回合的最小教学指令 / 当前题历史与用户消息）。
  **纯字符串装配**：不调模型、不读数据库、不决定"什么时候给答案"。

还没有的（各自的版本）：

- 聊天接入（V0.6.6）；
- 云端模型、Guard、错题图片（V0.7 / V0.8）。

**本版本仍然没有接进聊天**：`app/api/chat.py` 与 `app/main.py` 不引用本包，
对话行为与 V0.5 完全一致。对外仍然只有 V0.6.3 开的那一个口子——
`POST /api/sessions/{session_id}/teaching/reset`（`app/api/teaching.py`）。
V0.6.4 的评估器/状态机与 V0.6.5 的编译器**尚未被任何调用方使用**，
与 V0.6.2 的选择器当时一样，由 V0.6.6 统一接入。这条边界有源码级测试守着。

模块划分
--------
- `taxonomy`：唯一一份词表（9 策略 / 7 提示等级 / 4 教学状态 / 3 回合关系 /
  7 学生回答状态）
- `models`：`TeachingDecision` 与**唯一**的校验构造入口 `build_decision()`
- `selector`：V0.6.2 的映射表、默认决策表与 `StrategySelector`
- `state`：`TeachingState` 与**唯一**的校验构造入口 `build_state()`
- `relation`：回合关系判定（规则表 + 可替换的模型判定器）
- `evaluation`：学生回答评估（规则表 + 可替换的模型评估器）
- `state_machine`：`TeachingStateMachine`（按固定链推进提示等级）
- `compiler`：V0.6.5 的 `TeachingPromptCompiler`（决策 → 教学指令）
- `service`：`TeachingStateService`（领域层：读写状态、reset、判定关系）
- `errors`：结构化异常
- `base`：`TeachingEngine` 接口
"""

from app.teaching.base import TeachingEngine
from app.teaching.compiler import (
    ANSWER_FORBIDDEN_CLAUSE,
    ANSWER_GRANTED_CLAUSE,
    CONVERSATION_ROLES,
    HINT_LEVEL_DIRECTIVES,
    MAX_HISTORY_CHARS,
    MAX_HISTORY_TURNS,
    ROLE_ASSISTANT,
    ROLE_USER,
    STUDENT_CONTEXT_STRATEGIES,
    STRATEGY_DIRECTIVES,
    SYSTEM_RULES,
    CompiledTeachingPrompt,
    ConversationTurn,
    TeachingDirective,
    TeachingPromptCompiler,
    build_conversation_turn,
)
from app.teaching.errors import (
    EmptyStudentResponseError,
    EmptyTurnMessageError,
    InvalidStudentResponseError,
    InvalidTeachingPromptError,
    InvalidTeachingStateError,
    UnknownQuestionTypeError,
)
from app.teaching.evaluation import (
    EVALUATION_SYSTEM_PROMPT,
    STUDENT_RESPONSE_RULES,
    HybridStudentResponseEvaluator,
    ModelAssistedStudentResponseEvaluator,
    RuleBasedStudentResponseEvaluator,
    StudentResponseEvaluator,
    build_evaluation_prompt,
    build_student_response_evaluator,
)
from app.teaching.models import TeachingDecision, build_decision
from app.teaching.relation import (
    TURN_RELATION_RULES,
    HybridTurnRelationClassifier,
    ModelAssistedTurnRelationClassifier,
    RuleBasedTurnRelationClassifier,
    TurnRelationClassifier,
    build_turn_relation_classifier,
)
from app.teaching.selector import (
    QUESTION_TYPE_STRATEGY,
    REASON_QUESTION_TYPE_PREFIX,
    REASON_UNCLASSIFIED,
    STRATEGY_DEFAULTS,
    StrategyDefault,
    StrategySelector,
    select_decision,
)
from app.teaching.service import TeachingStateService, build_teaching_state_service
from app.teaching.state import TeachingState, build_state
from app.teaching.state_machine import (
    ENTRY_HINT_LEVEL,
    FINAL_ANSWER_HINT_LEVEL,
    HINT_ESCALATION_CHAIN,
    REQUEST_ANSWER_FAILED_ATTEMPTS_THRESHOLD,
    STEP_CHECK_HINT_LEVEL,
    TeachingStateMachine,
    TeachingTransition,
)
from app.teaching.taxonomy import (
    ALLOWED_HINT_LEVELS,
    FAILED_ATTEMPT_STATUSES,
    HINT_LEVELS,
    INACTIVE_TEACHING_STATUSES,
    MAX_HINT_LEVEL,
    MIN_HINT_LEVEL,
    STRATEGIES,
    STUDENT_RESPONSE_STATUSES,
    TEACHING_STATUSES,
    TURN_RELATIONS,
    HintLevel,
    StudentResponseStatus,
    TeachingStateStatus,
    TeachingStrategy,
    TurnRelation,
    hint_levels_allowed_for,
    is_hint_level_allowed,
)

__all__ = [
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
]
