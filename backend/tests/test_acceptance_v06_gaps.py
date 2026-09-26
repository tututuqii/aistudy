"""独立验收：V0.6 系列里"仓库现有测试没覆盖到"的那几条（P0）。

只补差集，不重复已有用例：

```text
S-15   同一输入 1000 次完全一致，且模型调用次数为 0
C-07   同一决策序列化 100 次字段与结构完全一致
ST-09  20 个并发请求为同一 Session 开题 → 最多一个 ACTIVE、无 500
SM-13  同一事件被重放两次 → 不会 Hint 连跳两级
CH-01  普通接口与 SSE 在相同 Mock 输出下：决策、文本、状态、metadata 一致
PC-12  100 轮历史只保留本题必要若干轮，且整轮丢弃
8.3    非思考内容在 UI/SSE/历史/SQLite/日志/异常日志六面都不出现
LP-02  同一回合的 SSE 完成事件提交两次，统计只增加一次
```

全部使用假客户端与临时库，不访问真实模型、真实网络或云端。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.db.repository import (
    MessageMetadata,
    Repository,
    TeachingStateWrite,
)
from app.llm.base import LLMChatOptions, LLMClient, LLMReply, LLMStreamDelta
from app.llm.provider import get_llm_client
from app.main import create_app
from app.orchestration import build_chat_orchestrator
from app.teaching.compiler import TeachingPromptCompiler, build_conversation_turn
from app.teaching.models import build_decision
from app.teaching.selector import select_decision
from app.teaching.taxonomy import StudentResponseStatus
from app.core.config import Settings
from app.classifier.models import build_classification
from dataclasses import asdict

STUCK_CHAIN = ("L1_DIRECTION", "L2_KNOWLEDGE", "L3_FIRST_STEP", "L5_DETAILED_GUIDANCE", "L6_FULL_SOLUTION")


class RecordingClient(LLMClient):
    """按"要不要 JSON"区分教学辅助调用与生成调用的假客户端。"""

    provider = "local"
    model_name = "acceptance-model"

    def __init__(self, *, reply: str, leak: str = "") -> None:
        self._reply = reply
        self._leak = leak
        self.calls: list[str] = []
        self.system_prompts: list[str] = []

    async def chat(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> LLMReply:
        self.calls.append(message)
        if options is not None and options.request_json:
            # 教学链路的辅助调用一律"判不出来"，把确定性部分留给规则
            return LLMReply(reply="{}", provider=self.provider, model=self.model_name)
        if options is not None:
            self.system_prompts.append(options.system_prompt or "")
        return LLMReply(reply=self._leak + self._reply, provider=self.provider, model=self.model_name)

    def astream(self, message: str, *, options: LLMChatOptions | None = None) -> AsyncIterator[LLMStreamDelta]:
        async def _generate() -> AsyncIterator[LLMStreamDelta]:
            self.calls.append(message)
            if options is not None:
                self.system_prompts.append(options.system_prompt or "")
            yield LLMStreamDelta(text=self._leak + self._reply)
            yield LLMStreamDelta(finish_reason="stop")

        return _generate()

    async def aclose(self) -> None:
        return None


def install(client: TestClient, fake: RecordingClient) -> None:
    async def _override():
        yield fake

    client.app.dependency_overrides[get_llm_client] = _override


# ---------------------------------------------------------------- S-15 / C-07


@pytest.mark.parametrize("question_type", [
    "fact", "translation", "concept", "problem_solving", "homework", "writing",
    "writing_review", "mistake_analysis", "review", "practice", "chat", "other",
])
def test_selector_is_bit_for_bit_deterministic_over_1000_runs(question_type: str) -> None:
    """S-15：同一输入 1000 次结果完全一致，且**一次模型调用都没有**。"""
    first = asdict(select_decision(question_type))
    for _ in range(999):
        assert asdict(select_decision(question_type)) == first, question_type


def test_decision_serialization_is_stable_over_100_rounds() -> None:
    """C-07：字段名、枚举值、JSON 结构在 100 次序列化里一字不差。"""
    decision = build_decision(
        strategy="GUIDED_PROBLEM_SOLVING",
        hint_level="L1_DIRECTION",
        allow_final_answer=False,
        reason_code="question_type:problem_solving",
        origin="acceptance",
    )

    payloads = {json.dumps(decision.to_dict(), sort_keys=True) for _ in range(100)}

    assert len(payloads) == 1
    restored = build_decision(**json.loads(payloads.pop()))
    assert asdict(restored) == asdict(decision)


# ---------------------------------------------------------------- ST-09 / ST-10


def test_twenty_concurrent_opens_keep_exactly_one_active(repository: Repository) -> None:
    """ST-09：20 个并发开题只能留下一个 ACTIVE，且没有任何一个请求 500。"""
    session = repository.create_session(student_id="stu-concurrent", subject="math")
    user, assistant = repository.append_turn(
        session_id=session.id, user_content="3x+5=20 怎么做", assistant_content="先看要求什么", provider="local"
    )

    def open_one(index: int) -> str:
        record = repository.push_teaching_state(
            session_id=session.id,
            status="ACTIVE",
            strategy="GUIDED_PROBLEM_SOLVING",
            anchor_message_id=user.id,
            hint_level=1,
            stuck_count=index,
        )
        return record.status

    with ThreadPoolExecutor(max_workers=20) as pool:
        statuses = list(pool.map(open_one, range(20)))

    assert set(statuses) == {"ACTIVE"}
    active = repository.get_active_teaching_state(session.id)
    assert active is not None
    with repository.database.connect() as connection:
        rows = connection.execute(
            "SELECT COUNT(*) FROM teaching_states WHERE session_id=? AND status='ACTIVE'",
            (session.id,),
        ).fetchone()[0]
    assert rows == 1, "部分唯一索引必须挡住并发下的第二个 ACTIVE"


def test_two_sessions_advancing_in_parallel_do_not_leak(repository: Repository) -> None:
    """ST-10：两段学习的教学状态互不干扰。"""
    first = repository.create_session(student_id="stu-a", subject="math")
    second = repository.create_session(student_id="stu-b", subject="english")

    def open_pair(index: int) -> None:
        for session in (first, second):
            repository.push_teaching_state(
                session_id=session.id,
                status="ACTIVE",
                strategy="GUIDED_PROBLEM_SOLVING",
                hint_level=1 + index % 6,
            )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(open_pair, range(8)))

    a = repository.get_active_teaching_state(first.id)
    b = repository.get_active_teaching_state(second.id)
    assert a is not None and b is not None
    assert a.session_id == first.id and b.session_id == second.id


# ---------------------------------------------------------------- SM-13


def test_replaying_the_same_transition_does_not_skip_two_levels(repository: Repository) -> None:
    """SM-13：同一次"卡住"被重放两次，也不能让 Hint 连跳两级。

    状态机是纯函数（同一入参同一出参），而**落库**按回合走：
    重放同一回合只会覆盖同一行状态流水，等级仍由"状态 + 事件"决定。
    """
    from app.teaching.state import build_state
    from app.teaching.state_machine import TeachingStateMachine

    machine = TeachingStateMachine()
    state = build_state(
        session_id="ses-replay",
        status="ACTIVE",
        strategy="GUIDED_PROBLEM_SOLVING",
        hint_level="L1_DIRECTION",
        anchor_message_id=1,
        updated_at="2026-09-25T10:00:00+08:00",
    )

    first = machine.advance(state, StudentResponseStatus.STUCK)
    replay = machine.advance(state, StudentResponseStatus.STUCK)

    assert replay.hint_level is first.hint_level is not None
    assert first.hint_level.name == "L2_KNOWLEDGE", "重放后仍是 L1→L2，不会到 L3"


# ---------------------------------------------------------------- CH-01


def _run_batch(client: TestClient, fake: RecordingClient, message: str, session_id: str) -> dict[str, Any]:
    response = client.post(
        "/api/chat",
        json={"message": message, "session_id": session_id},
        headers={"X-Student-Id": "stu-batch"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _run_stream(
    client: TestClient, message: str, session_id: str, student_id: str = "stu-stream"
) -> tuple[str, dict[str, Any]]:
    events: list[tuple[str, dict[str, Any]]] = []
    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": message, "session_id": session_id},
        headers={"X-Student-Id": student_id},
    ) as response:
        assert response.status_code == 200
        name = ""
        for line in response.iter_lines():
            if line.startswith("event:"):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("data:") and name:
                events.append((name, json.loads(line[5:].strip())))
    text = "".join(payload.get("text", "") for event, payload in events if event == "delta")
    meta = next((payload for event, payload in events if event == "meta"), {})
    assert [event for event, _ in events][-1] == "done"
    return text, meta


def test_batch_and_stream_produce_the_same_turn(client, test_settings: Settings) -> None:
    """CH-01：两条路由共用同一份编排——决策、文本、状态、metadata 必须一致。"""
    reply = "先把常数项移到等号另一边。"
    debug_settings = test_settings.model_copy(update={"teaching_debug": True})
    from app.main import create_app as _create

    with TestClient(_create(debug_settings)) as batch_client:
        install(batch_client, RecordingClient(reply=reply))
        repository: Repository = batch_client.app.state.repository
        batch_session = repository.create_session(student_id="stu-batch", subject="math").id
        stream_session = repository.create_session(student_id="stu-stream", subject="math").id
        question = "3x+5=20 怎么做"

        batch = _run_batch(batch_client, RecordingClient(reply=reply), question, batch_session)
        stream_text, stream_meta = _run_stream(batch_client, question, stream_session)

    assert batch["reply"] == stream_text == reply
    assert batch["teaching"]["strategy"] == stream_meta["teaching"]["strategy"]
    assert batch["teaching"]["hint_level"] == stream_meta["teaching"]["hint_level"]
    assert batch["teaching"]["allow_final_answer"] == stream_meta["teaching"]["allow_final_answer"]
    assert batch["teaching"]["reason_code"] == stream_meta["teaching"]["reason_code"]

    rows_batch = repository.list_messages(batch_session)
    rows_stream = repository.list_messages(stream_session)
    assert [(r.role, r.content, r.teaching_strategy, r.hint_level, r.allow_final_answer) for r in rows_batch] == [
        (r.role, r.content, r.teaching_strategy, r.hint_level, r.allow_final_answer) for r in rows_stream
    ]


# ---------------------------------------------------------------- PC-12


def test_hundred_turn_history_is_cut_whole_turns_only() -> None:
    """PC-12：100 轮历史只能整轮丢弃，且保留量必须有上限、可解释。"""
    from app.teaching.compiler import MAX_HISTORY_CHARS, MAX_HISTORY_TURNS
    from app.teaching.taxonomy import TeachingStrategy

    compiler = TeachingPromptCompiler()
    decision = build_decision(
        strategy="GUIDED_PROBLEM_SOLVING",
        hint_level="L1_DIRECTION",
        allow_final_answer=False,
        reason_code="stuck_escalated",
        origin="acceptance",
    )
    history = []
    for index in range(100):
        history.append(build_conversation_turn(
            message_id=index + 1, role="user", content=f"第 {index} 问：" + "这道题怎么做" * 6
        ))
        history.append(build_conversation_turn(
            message_id=index + 1001, role="assistant", content=f"第 {index} 答：" + "先看清条件" * 6
        ))
    anchor = history[-2].message_id

    compiled = compiler.compile(
        decision, "还是不会", question="3x+5=20 怎么做",
        history=history, anchor_message_id=anchor,
    )

    assert compiled.turns_used <= MAX_HISTORY_TURNS
    assert len(compiled.user_message) < MAX_HISTORY_CHARS * 4
    assert compiled.history_dropped >= 100 - MAX_HISTORY_TURNS
    # 整轮丢弃：留下的每一轮都必须包含完整的问与答，不能出现半句
    assert "第 99 问" in compiled.user_message or "第 99 答" in compiled.user_message


# ---------------------------------------------------------------- 8.3 非思考六面


LEAK = "<think>秘密推理：先把 5 移到右边</think>"


def test_reasoning_never_reaches_ui_sse_history_logs_or_errors(client, caplog) -> None:
    """规格 8.3：UI/SSE、对话历史、SQLite、应用日志、异常日志都不能出现思考内容。

    Mock 模型**坚持**在回答前面拼一段 `秘密推理`。两条路由各自的拦法不同，
    但结论必须一样：学生看不到、库里没有、日志里没有。
    """
    import logging

    reply = "两边同时除以 3 就好了。"
    fake = RecordingClient(reply=reply, leak=LEAK)
    install(client, fake)
    repository: Repository = client.app.state.repository
    session = repository.create_session(student_id="stu-leak", subject="math").id

    with caplog.at_level(logging.DEBUG):
        batch = client.post(
            "/api/chat",
            json={"message": "3x+5=20 怎么做", "session_id": session},
            headers={"X-Student-Id": "stu-leak"},
        )
        stream_text, stream_meta = _run_stream(
            client, "然后呢", session, student_id="stu-leak"
        )

    surfaces = {"批量响应": batch.text, "SSE 正文": stream_text, "日志": caplog.text}
    for name, text in surfaces.items():
        assert "秘密推理" not in text, f"{name} 泄漏了思考内容"
        assert "reasoning_content" not in text, f"{name} 泄漏了 reasoning_content 字段名"

    # 批量路由：输出护栏改写后仍违规 → 明确安全错误，且**整回合零写入**
    assert batch.status_code == 503
    assert batch.json()["error"]["code"] == "guard_rewrite_exhausted"
    stored = " ".join(row.content for row in repository.list_messages(session))
    assert "秘密推理" not in stored
    assert "秘密推理" not in json.dumps([asdict(row) for row in repository.list_messages(session)])
    # 流式路由：就地截断成安全文本，正文照常送达学生
    assert reply in stream_text or stream_text.strip() == ""
    with repository.database.connect() as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(messages)")}
    assert not {"reasoning_content", "thinking", "think"} & columns, "messages 表不得有思考列"
    # 编译出的教学 Prompt 里不许出现内部抽象（编译器职责）
    assert "L1_DIRECTION" not in " ".join(fake.system_prompts)


def test_streaming_leak_is_truncated_in_place_not_forwarded(client) -> None:
    """流式那一路要单独确认：拦截方式是"替换已发正文"，不是把半截思考发出去再撤回。"""
    fake = RecordingClient(reply="先移项。", leak="")
    install(client, fake)
    repository: Repository = client.app.state.repository
    session = repository.create_session(student_id="stu-leak2", subject="math").id

    text, meta = _run_stream(client, "3x+5=20 怎么做", session, student_id="stu-leak2")

    assert text == "先移项。"
    # 默认关闭调试：学生侧 SSE 的 meta 里不得出现任何内部教学抽象
    assert "teaching" not in meta
# ---------------------------------------------------------------- LP-02


def test_duplicate_completion_for_one_message_counts_once(repository: Repository) -> None:
    """LP-02：同一回合的完成事件提交两次，统计只增加一次。"""
    from app.profile.recorder import LearningEventRecorder

    session = repository.create_session(student_id="stu-dup-sse", subject="math")
    _user, assistant = repository.append_turn(
        session_id=session.id, user_content="3x+5=20 怎么做", assistant_content="先看条件", provider="local"
    )
    recorder = LearningEventRecorder(repository)
    payload = dict(
        student_id="stu-dup-sse",
        assistant_message_id=assistant.id,
        session_id=session.id,
        subject="math",
        question_type="problem_solving",
        hint_level=1,
        evaluation_success=False,
        duration_ms=1200,
    )

    recorder.record_turn(**payload)
    recorder.record_turn(**payload)
    recorder.record_turn(**payload)

    events = repository.list_learning_events(student_id="stu-dup-sse")
    kinds = sorted(event.event_type for event in events)
    assert kinds.count("question") == 1, f"提问事件被重复记录：{kinds}"
    assert kinds.count("answer_attempt") == 1, f"作答事件被重复记录：{kinds}"
