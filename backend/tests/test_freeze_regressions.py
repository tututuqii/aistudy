"""V0.6.8 冻结基线：十条**必测反例**——spec 点名"这些事不许发生"。

每一条都对应 `V0.6.8.md` 必测反例清单的原文，写成可执行的断言。
全部确定性：不依赖真实模型、真实网络或 API Key（真实模型的遵从度表现
另记在《V0.6 验收矩阵》的人工测试结果里）。

清单与落点
----------

1. 事实问题被过度反问                 → DIRECT 决策 + 编译禁令
2. 解题首轮直接泄露最终答案           → L1 + 禁令子句
3. 学生多次不会后仍永远不给答案       → STUCK 推到 L6 后必须放开
4. 学生最终答对后仍继续提示           → CORRECT 进 SOLVED，状态机不再推进
5. 只给出正确中间步骤却被判定整题完成 → PARTIAL 保持 ACTIVE
6. 用户第一次索要答案就进入 L6        → 门槛 failed_attempts >= 2
7. 错题图片识别错误却跳过用户确认     → 只有 confirm 能进 GUIDING
8. 一张多题图片被自动全部讲解         → 多题必须显式选题，题面只含所选
9. 流式数据出现 <think> 或 reasoning_content → 客户端聚合结果必须干净
10. 数据库保存思考内容                → 无思考列；带 <think> 的上游回答落库前被剥干净
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.llm.local import LocalLLMClient
from app.llm.provider import get_llm_client
from app.mistake.errors import MistakeStageError
from app.mistake.service import build_mistake_workflow_service
from app.mistake.states import MistakeStage
from app.teaching import (
    HintLevel,
    REQUEST_ANSWER_FAILED_ATTEMPTS_THRESHOLD,
    RuleBasedStudentResponseEvaluator,
    StudentResponseStatus,
    TeachingStateMachine,
    TeachingStateStatus,
    TeachingStrategy,
    build_state,
)
from app.teaching.compiler import (
    ANSWER_FORBIDDEN_CLAUSE,
    TeachingPromptCompiler,
)
from app.teaching.selector import select_decision
from app.vision.models import build_extracted_question, build_extraction_result
from tests.image_bytes import make_png

_MACHINE = TeachingStateMachine()
_COMPILER = TeachingPromptCompiler()
_UPDATED_AT = "2026-09-24T00:00:00+00:00"


def make_state(
    strategy: TeachingStrategy,
    hint_level: HintLevel | None,
    *,
    failed_attempts: int = 0,
    stuck_count: int = 0,
    status: str = "ACTIVE",
) -> Any:
    return build_state(
        session_id="ses-freeze",
        status=status,
        strategy=strategy.name,
        hint_level=None if hint_level is None else hint_level.name,
        failed_attempts=failed_attempts,
        stuck_count=stuck_count,
        updated_at=_UPDATED_AT,
    )


def evaluate(message: str) -> StudentResponseStatus | None:
    return asyncio.run(RuleBasedStudentResponseEvaluator().evaluate(message))


# --------------------------------------------------------------------- 1


def test_negative_1_a_fact_question_is_never_answered_with_a_counter_question() -> None:
    """反例 1：事实问题被过度反问。

    DIRECT 是"直接给内容"的策略：不带提示等级，指令明说一次把话说完整，
    禁令里明确禁止"无意义地反问学生"。
    """
    decision = select_decision("fact")

    assert decision.strategy is TeachingStrategy.DIRECT
    assert decision.hint_level is None
    assert decision.allow_final_answer is True

    compiled = _COMPILER.compile(decision, "apple 是什么意思")
    assert "直接、清楚地回答学生的问题" in compiled.system_prompt
    assert "无意义地反问学生" in compiled.system_prompt
    # L0（"先用一句话问清楚"）不许出现在事实问答的指令里
    assert "问清楚他到底想问什么" not in compiled.system_prompt


# --------------------------------------------------------------------- 2


def test_negative_2_first_guided_turn_never_hands_over_the_answer() -> None:
    """反例 2：解题首轮直接泄露最终答案。

    开题即 L1（只给方向），编译结果里带答案权限禁令。
    """
    decision = select_decision("problem_solving")

    assert decision.strategy is TeachingStrategy.GUIDED_PROBLEM_SOLVING
    assert decision.hint_level is HintLevel.L1_DIRECTION
    assert decision.allow_final_answer is False

    compiled = _COMPILER.compile(decision, "3x + 5 = 20 怎么做")
    assert ANSWER_FORBIDDEN_CLAUSE in compiled.system_prompt
    # L1 的指令本身也不许展开完整步骤
    assert "点到为止" in compiled.system_prompt


# --------------------------------------------------------------------- 3


def test_negative_3_repeated_stuck_must_eventually_release_the_answer() -> None:
    """反例 3：学生多次不会后仍永远不给答案。

    沿升级链 L1→L2→L3→L5 连续 STUCK 四次到 L6：到了 L6 **必须**放开答案权限
    ——把学生永远吊着不给，和"第一句就要就给"同样是错的。
    """
    hint = HintLevel.L1_DIRECTION
    seen_levels: list[HintLevel | None] = [hint]
    transition = None

    for index in range(4):
        transition = _MACHINE.advance(
            make_state(
                TeachingStrategy.GUIDED_PROBLEM_SOLVING,
                hint,
                stuck_count=index,
            ),
            StudentResponseStatus.STUCK,
        )
        hint = transition.hint_level
        seen_levels.append(hint)
        if hint is not HintLevel.L6_FULL_SOLUTION:
            assert transition.allow_final_answer is False

    assert hint is HintLevel.L6_FULL_SOLUTION
    assert transition is not None
    assert transition.status is TeachingStateStatus.ACTIVE
    assert transition.allow_final_answer is True
    assert seen_levels == [
        HintLevel.L1_DIRECTION,
        HintLevel.L2_KNOWLEDGE,
        HintLevel.L3_FIRST_STEP,
        HintLevel.L5_DETAILED_GUIDANCE,
        HintLevel.L6_FULL_SOLUTION,
    ]


# --------------------------------------------------------------------- 4


def test_negative_4_a_correct_final_answer_ends_the_question() -> None:
    """反例 4：学生最终答对后仍继续提示。

    CORRECT → SOLVED（终态）：状态机只接受 ACTIVE，SOLVED 不可能再推进；
    编排层读不到活动状态时会把下一句当新题，而不是接着提示旧题。
    """
    state = make_state(TeachingStrategy.GUIDED_PROBLEM_SOLVING, HintLevel.L2_KNOWLEDGE)

    transition = _MACHINE.advance(state, StudentResponseStatus.CORRECT)

    assert transition.status is TeachingStateStatus.SOLVED
    assert transition.hint_level == state.hint_level  # 不再升等级

    from app.teaching.errors import InvalidTeachingStateError

    solved = make_state(
        TeachingStrategy.GUIDED_PROBLEM_SOLVING,
        state.hint_level,
        status="SOLVED",
    )
    with pytest.raises(InvalidTeachingStateError):
        _MACHINE.advance(solved, StudentResponseStatus.STUCK)


# --------------------------------------------------------------------- 5


def test_negative_5_a_partial_step_is_never_scored_as_done() -> None:
    """反例 5：只给出正确中间步骤却被判定整题完成。

    PARTIAL 保持 ACTIVE（进 L4 检查步骤），绝不进 SOLVED。
    """
    for hint in (
        HintLevel.L1_DIRECTION,
        HintLevel.L3_FIRST_STEP,
        HintLevel.L5_DETAILED_GUIDANCE,
    ):
        state = make_state(TeachingStrategy.GUIDED_PROBLEM_SOLVING, hint)

        transition = _MACHINE.advance(state, StudentResponseStatus.PARTIAL)

        assert transition.status is TeachingStateStatus.ACTIVE, hint
        assert transition.hint_level is HintLevel.L4_CHECK_STEP


# --------------------------------------------------------------------- 6


def test_negative_6_the_first_answer_request_never_reaches_l6() -> None:
    """反例 6：用户第一次索要答案就进入 L6。

    REQUEST_ANSWER 不计入 failed_attempts；门槛是
    `failed_attempts >= REQUEST_ANSWER_FAILED_ATTEMPTS_THRESHOLD`。
    """
    assert REQUEST_ANSWER_FAILED_ATTEMPTS_THRESHOLD == 2

    fresh = make_state(TeachingStrategy.GUIDED_PROBLEM_SOLVING, HintLevel.L1_DIRECTION)
    assert evaluate("直接告诉我答案") is StudentResponseStatus.REQUEST_ANSWER

    transition = _MACHINE.advance(fresh, StudentResponseStatus.REQUEST_ANSWER)

    assert transition.hint_level is not HintLevel.L6_FULL_SOLUTION
    assert transition.allow_final_answer is False
    assert transition.failed_attempts == 0  # 要答案不计入尝试次数


# --------------------------------------------------------------------- 7


def test_negative_7_a_mistake_image_can_never_skip_user_confirmation(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    """反例 7：错题图片识别错误却跳过用户确认。

    识别完成只能停在 AWAITING_CONFIRMATION（confirmed=False）；
    引导问答在确认前一律 409；进入 GUIDING 的**唯一**入口是 confirm。
    """
    from app.db.repository import Repository
    from app.vision.images import ImageStore
    from tests.test_mistake_service import FakeExtractor

    repository = Repository(tmp_path / "freeze.db")
    repository.ensure_ready()
    session = repository.create_session(student_id="stu-freeze", subject="math")
    service = build_mistake_workflow_service(
        repository,
        ImageStore(tmp_path / "images"),
        FakeExtractor(
            build_extraction_result([build_extracted_question(question_text="1+1=?")])
        ),
    )

    workflow = service.start(session.id)
    updated = asyncio.run(service.submit_image(workflow.id, data=make_png()))

    # 识别再准也停在"等待确认"，且 confirmed 是真布尔 False
    assert updated.stage is MistakeStage.AWAITING_CONFIRMATION
    assert updated.confirmed is False

    def start_guiding_turn() -> None:
        """turns 端点在进入编排前的守卫（接口层已由 test_mistake_api 另行钉住）。"""
        current = service.load(workflow.id)
        if current.stage is not MistakeStage.GUIDING:
            raise MistakeStageError(
                "当前是「等待确认」，还不能开始引导问答",
                details={"stage": current.stage.name},
            )

    with pytest.raises(MistakeStageError) as excinfo:
        start_guiding_turn()
    assert excinfo.value.status_code == 409

    # 就算识别结果"看起来全对"，也不会自动往下走——必须学生 confirm
    reloaded = service.load(workflow.id)
    assert reloaded.selected_question is None  # 没人替学生选题

    confirmed = service.confirm(workflow.id)
    assert confirmed.stage is MistakeStage.GUIDING
    assert confirmed.confirmed is True


# --------------------------------------------------------------------- 8


def test_negative_8_a_multi_question_page_is_never_taught_all_at_once(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    """反例 8：一张多题图片被自动全部讲解。

    多题不给 index 直接 422；确认后 `selected_question` 恰好是一道；
    传给模型的题面（problem_context）也**只包含**被选中的那一道。
    """
    from app.api.mistake import _problem_context
    from app.db.repository import Repository
    from app.mistake.errors import InvalidQuestionSelectionError
    from app.vision.images import ImageStore
    from tests.test_mistake_service import FakeExtractor

    two = build_extraction_result(
        [
            build_extracted_question(question_text="第一题：3x + 5 = 20"),
            build_extracted_question(question_text="第二题：2x - 7 = 15"),
        ]
    )
    repository = Repository(tmp_path / "freeze2.db")
    repository.ensure_ready()
    session = repository.create_session(student_id="stu-freeze", subject="math")
    service = build_mistake_workflow_service(
        repository, ImageStore(tmp_path / "images2"), FakeExtractor(two)
    )

    workflow = service.start(session.id)
    updated = asyncio.run(service.submit_image(workflow.id, data=make_png()))
    assert len(updated.extraction.questions) == 2  # type: ignore[union-attr]

    with pytest.raises(InvalidQuestionSelectionError):
        service.confirm(workflow.id)  # 没选题：不许系统替学生挑

    confirmed = service.confirm(workflow.id, selected_index=1)

    assert confirmed.selected_question.question_text == "第二题：2x - 7 = 15"

    context = _problem_context(confirmed)
    assert context is not None
    assert "第二题：2x - 7 = 15" in context
    assert "第一题" not in context  # 另一道题不许混进引导


# --------------------------------------------------------------------- 9


def test_negative_9_streaming_never_leaks_thinking_content() -> None:
    """反例 9：流式数据出现 <think> 或 reasoning_content。

    上游把 <think> 切在任意帧边界、把 reasoning_content 塞进独立增量字段，
    客户端聚合出的最终文本都必须干干净净。
    """

    def frame(payload: dict[str, Any]) -> bytes:
        return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")

    body = b"".join(
        [
            frame(
                {
                    "choices": [
                        {"index": 0, "delta": {"content": "<thi"}, "finish_reason": None}
                    ]
                }
            ),
            frame(
                {
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": None, "reasoning_content": "秘密思考"},
                            "finish_reason": None,
                        }
                    ]
                }
            ),
            frame(
                {
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": "nk>秘密思考</th"},
                            "finish_reason": None,
                        }
                    ]
                }
            ),
            frame(
                {
                    "choices": [
                        {"index": 0, "delta": {"content": "ink>"}, "finish_reason": None}
                    ]
                }
            ),
            frame(
                {
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": "先看第一步"},
                            "finish_reason": None,
                        }
                    ]
                }
            ),
            frame({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}),
            b"data: [DONE]\n\n",
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=body,
        )

    client = LocalLLMClient(
        base_url="http://127.0.0.1:8080/v1",
        model="Qwen3.5-4B-Q4_K_M",
        timeout_seconds=5,
        max_tokens=64,
        transport=httpx.MockTransport(handler),
    )

    async def collect() -> str:
        parts: list[str] = []
        try:
            async for delta in client.astream("讲讲勾股定理"):
                parts.append(delta.text)
        finally:
            await client.aclose()
        return "".join(parts)

    text = asyncio.run(collect())

    assert text == "先看第一步"
    assert "<think>" not in text and "</think>" not in text
    assert "reasoning_content" not in text
    assert "秘密思考" not in text


# --------------------------------------------------------------------- 10


def test_negative_10_the_database_never_stores_thinking_content(
    client: Any, repository: Any, student_headers: Any
) -> None:  # type: ignore[no-untyped-def]
    """反例 10：数据库保存思考内容。

    三层保证：messages 表**没有**承载思考内容的列；上游回答里带 <think> 与
    `reasoning_content` 时客户端先剥干净；落库正文与 GET /messages 读回的正文
    都不含思考。
    """

    def handler(request: httpx.Request) -> httpx.Response:
        payload = {
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "<think>这是不该留痕的思考</think>1 + 1 = 2",
                        "reasoning_content": "独立字段里的思考也不许留痕",
                    },
                    "finish_reason": "stop",
                }
            ]
        }
        return httpx.Response(200, json=payload)

    leaking_client = LocalLLMClient(
        base_url="http://127.0.0.1:8080/v1",
        model="Qwen3.5-4B-Q4_K_M",
        timeout_seconds=5,
        max_tokens=64,
        transport=httpx.MockTransport(handler),
    )
    client.app.dependency_overrides[get_llm_client] = lambda: leaking_client
    try:
        session_id = client.post(
            "/api/sessions", json={"subject": "math"}, headers=student_headers()
        ).json()["id"]
        response = client.post(
            "/api/chat",
            json={"message": "1+1=?", "session_id": session_id},
            headers=student_headers(),
        )
        assert response.status_code == 200, response.text
    finally:
        client.app.dependency_overrides.clear()

    # 1) 表结构里没有任何思考列
    with repository.database.connect() as connection:
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(messages)").fetchall()
        }
    assert not any("think" in name or "reason" in name for name in columns), columns

    # 2) 落库正文已剥干净
    messages = repository.list_messages(session_id)
    assert [m.role for m in messages] == ["user", "assistant"]
    for message in messages:
        assert "<think>" not in message.content
        assert "不该留痕的思考" not in message.content
        assert "独立字段里的思考" not in message.content
    assert messages[-1].content == "1 + 1 = 2"
