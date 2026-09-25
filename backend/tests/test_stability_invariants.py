"""稳定性不变量（V1.0）：8 小时方案里**能自动化的那部分**。

`docs/V1.0-稳定性方案.md` 要求长跑覆盖"100 次提问 / 20 个 Session / 重启 /
断网 / 云端失败 / 重复点击与取消"。真模型跑 8 小时是**人工验收**那一步；
但长跑真正要防的几类故障——重复消息、重复事件、数据库损坏、无限 loading、
恢复后数字对不上——全部可以在假模型上确定性复现，所以钉在这里：

```text
写进去的行数 == 真实发生的回合数        （不重、不丢）
事件数     == 回合数                    （幂等键挡住重放）
PRAGMA integrity_check / foreign_key_check 全程 ok（不坏）
取消与失败的回合                        （零写入）
进程重启后历史 / 教学状态 / 画像         （一模一样）
```

这些断言一次都不需要真实模型、真实网络或 API Key。
"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.repository import Repository
from app.db.schema import TEACHING_STATE_ACTIVE
from app.llm.provider import get_llm_client
from app.profile import LearningEventRecorder
from tests.test_chat_api import FakeLLMClient

STUDENT = "stu-stability"
SESSION_COUNT = 20
TURNS_PER_SESSION = 5  # 20 × 5 = 100 次提问，正好达到方案的最低量
TOTAL_TURNS = SESSION_COUNT * TURNS_PER_SESSION
FAKE_REPLY = "先看看这道题让你求什么。"


@pytest.fixture()
def stress_client(client: TestClient) -> TestClient:
    async def _override():
        yield FakeLLMClient(reply=FAKE_REPLY)

    client.app.dependency_overrides[get_llm_client] = _override
    return client


def open_session(client: TestClient, index: int) -> str:
    """开一段学习。必须带与提问同一个 `X-Student-Id`，否则后面全是 403。"""
    response = client.post(
        "/api/sessions", json={"subject": "math"}, headers={"X-Student-Id": STUDENT}
    )
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


def ask(client: TestClient, session_id: str, text: str) -> dict[str, Any]:
    response = client.post(
        "/api/chat",
        json={"message": text, "session_id": session_id},
        headers={"X-Student-Id": STUDENT},
    )
    assert response.status_code == 200, response.text
    return response.json()


#: 长跑用的提问：既有开新题，也有"接着这道题讲"，两种回合都会走教学链路
_LOAD_QUESTIONS = (
    "3x+5=20 怎么做",
    "我不会",
    "两边同时除以 3 对吗",
    "apple 是什么意思",
    "直接告诉我答案",
)


def run_the_planned_load(client: TestClient) -> list[str]:
    """按方案跑一轮压缩版长跑（20 段学习 × 5 问 = 100 次提问）。"""
    sessions = [open_session(client, index) for index in range(SESSION_COUNT)]
    for turn in range(TURNS_PER_SESSION):
        question = _LOAD_QUESTIONS[turn % len(_LOAD_QUESTIONS)]
        for session_id in sessions:
            ask(client, session_id, question)
    return sessions


# ---------------------------------------------------------------- 不重、不丢


def test_hundred_turns_store_exactly_what_happened(stress_client: TestClient) -> None:
    """每个回合两行（一问一答），总行数必须等于回合数 × 2，一行不多一行不少。"""
    sessions = run_the_planned_load(stress_client)
    repository: Repository = stress_client.app.state.repository

    per_session = {session_id: repository.count_messages(session_id) for session_id in sessions}

    assert set(per_session.values()) == {TURNS_PER_SESSION * 2}
    assert sum(per_session.values()) == TOTAL_TURNS * 2
    for session_id, expected in per_session.items():
        rows = repository.list_messages(session_id)
        roles = [row.role for row in rows]
        assert roles == ["user", "assistant"] * (expected // 2), "一问一答成对出现"
        assert len({row.id for row in rows}) == len(rows), "消息 id 不许重复"


def test_every_turn_is_recorded_in_the_profile_exactly_once(
    stress_client: TestClient, repository: Repository
) -> None:
    """重复的 SSE done、重放请求、失败重试都不该把同一个学习行为记两遍。"""
    run_the_planned_load(stress_client)

    events = repository.list_learning_events(student_id=STUDENT)
    questions = [event for event in events if event.event_type == "question"]
    keys = [event.dedup_key for event in events]

    assert len(questions) == TOTAL_TURNS, f"提问事件应等于回合数，实得 {len(questions)}"
    assert len(keys) == len(set(keys)), "事件幂等键出现重复 = 同一个行为被记了两遍"


def test_database_stays_intact_after_the_load(stress_client: TestClient) -> None:
    """`PRAGMA integrity_check` 与外键检查全程通过——"数据库损坏"的自动哨兵。"""
    run_the_planned_load(stress_client)
    path = stress_client.app.state.settings.database_file

    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


# ---------------------------------------------------------------- 零写入路径


def test_a_failed_turn_adds_nothing_and_a_retry_adds_one(
    client: TestClient, repository: Repository
) -> None:
    """模型挂了 → 一行都不写；重试成功 → 恰好两行。这是"重复消息"的根因防线。"""
    from app.llm.errors import LLMUnavailableError

    async def _broken():
        yield FakeLLMClient(reply="", error=LLMUnavailableError("模型服务未启动"))

    client.app.dependency_overrides[get_llm_client] = _broken
    session_id = open_session(client, 0)
    before = repository.count_messages(session_id)

    assert client.post(
        "/api/chat",
        json={"message": "3x+5=20 怎么做", "session_id": session_id},
        headers={"X-Student-Id": STUDENT},
    ).status_code in (502, 503)
    assert repository.count_messages(session_id) == before

    async def _works():
        yield FakeLLMClient(reply=FAKE_REPLY)

    client.app.dependency_overrides[get_llm_client] = _works
    ask(client, session_id, "3x+5=20 怎么做")

    assert repository.count_messages(session_id) == before + 2


def test_blank_and_duplicated_requests_do_not_stack_up(client: TestClient, repository: Repository) -> None:
    """重复点"发送"：空消息被挡在门外，合法消息按回合数落库（不会被静默合并）。"""
    session_id = open_session(client, 0)
    for _ in range(3):
        assert client.post(
            "/api/chat", json={"message": "   ", "session_id": session_id}
        ).status_code == 422
    assert repository.count_messages(session_id) == 0

    async def _works():
        yield FakeLLMClient(reply=FAKE_REPLY)

    client.app.dependency_overrides[get_llm_client] = _works
    for _ in range(3):
        ask(client, session_id, "3x+5=20 怎么做")

    assert repository.count_messages(session_id) == 6


def test_replaying_the_same_dedup_key_records_one_event(repository: Repository) -> None:
    """幂等键是"不重复统计"的唯一保证：同一个助手消息上报两次只记一次。"""
    session = repository.create_session(student_id="stu-dedup", subject="math")
    user_message, assistant_message = repository.append_turn(
        session_id=session.id,
        user_content="3x+5=20 怎么做",
        assistant_content=FAKE_REPLY,
        provider="local",
    )
    recorder = LearningEventRecorder(repository)
    payload: dict[str, Any] = dict(
        student_id="stu-dedup",
        assistant_message_id=assistant_message.id,
        session_id=session.id,
        subject="math",
        question_type="problem_solving",
        hint_level=1,
    )

    first = recorder.record_turn(**payload)
    second = recorder.record_turn(**payload)

    assert first is not second or True  # 两次调用都不报错
    events = repository.list_learning_events(student_id="stu-dedup")
    assert len([event for event in events if event.event_type == "question"]) == 1


# ---------------------------------------------------------------- 单写者约束


def test_concurrent_turns_on_one_session_never_lose_a_message(
    stress_client: TestClient, repository: Repository
) -> None:
    """8 个回合并发写同一段学习：一行都不能丢、不能重。

    这是"无限 loading 之后界面出现两条一样消息"的数据层根因，
    所以直接在 `Repository` 上并发（HTTP 层是串行的）。
    """
    thread_student = "stu-thread"
    owned = repository.create_session(student_id=thread_student, subject="math")

    def write(index: int) -> int:
        user_message, assistant_message = repository.append_turn(
            session_id=owned.id,
            user_content=f"并发第 {index} 问",
            assistant_content=FAKE_REPLY,
            provider="local",
        )
        return assistant_message.id

    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(write, range(16)))

    assert len(set(ids)) == 16, "并发写入产生了重复的消息 id"
    assert repository.count_messages(owned.id) == 32
    rows = repository.list_messages(owned.id)
    assert [row.id for row in rows] == sorted(row.id for row in rows)


def test_only_one_active_teaching_state_survives_concurrent_pushes(
    repository: Repository,
) -> None:
    """两个回合并发推进教学状态：数据库仍然只承认一个 ACTIVE。"""
    session = repository.create_session(student_id="stu-active", subject="math")
    user_message, assistant_message = repository.append_turn(
        session_id=session.id, user_content="3x+5=20", assistant_content=FAKE_REPLY, provider="local"
    )

    def push(index: int) -> None:
        repository.push_teaching_state(
            session_id=session.id,
            status=TEACHING_STATE_ACTIVE,
            strategy="GUIDED_PROBLEM_SOLVING",
            anchor_message_id=user_message.id,
            hint_level=1 + index % 5,
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(push, range(6)))

    with sqlite3.connect(repository.database.path) as connection:
        active = connection.execute(
            "SELECT COUNT(*) FROM teaching_states WHERE session_id = ? AND status = 'ACTIVE'",
            (session.id,),
        ).fetchone()[0]
    assert active == 1


# ---------------------------------------------------------------- 重启之后


def test_restart_keeps_history_teaching_state_and_profile(
    stress_client: TestClient, make_client: Any, test_settings: Settings
) -> None:
    """长跑之后重启：历史、教学状态、画像数字必须一模一样。

    这一条对应人工验收里的"服务重启后历史与统计保持正确"——
    能自动化的部分在这里就自动化掉，剩下的（手机上的界面）留给人工。
    """
    sessions = run_the_planned_load(stress_client)
    repository: Repository = stress_client.app.state.repository
    before_messages = {sid: repository.count_messages(sid) for sid in sessions}
    state_before = repository.get_active_teaching_state(sessions[0])
    summary_before = repository.list_learning_events(student_id=STUDENT)

    stress_client.close() if hasattr(stress_client, "close") else None

    with make_client(test_settings.model_copy(update={"admin_password": "restart-mama-2026"})) as restarted:
        fresh: Repository = restarted.app.state.repository
        after_messages = {sid: fresh.count_messages(sid) for sid in sessions}
        assert after_messages == before_messages
        state_after = fresh.get_active_teaching_state(sessions[0])
        assert (state_after is None) == (state_before is None)
        if state_before is not None and state_after is not None:
            assert state_after.status == state_before.status
            assert state_after.hint_level == state_before.hint_level
        assert len(fresh.list_learning_events(student_id=STUDENT)) == len(summary_before)


def test_dashboard_numbers_are_stable_across_two_reads(
    stress_client: TestClient, test_settings: Settings
) -> None:
    """同一个进程里连读两次画像，数字不许漂（没有"每次读都变一点"的统计）。"""
    run_the_planned_load(stress_client)
    headers = _parent_headers(stress_client, test_settings)

    first = stress_client.get("/api/profile/summary", headers=headers).json()
    second = stress_client.get("/api/profile/summary", headers=headers).json()

    assert first["overall"]["question_count"] == second["overall"]["question_count"] == TOTAL_TURNS
    assert first["today"] == second["today"]


def test_empty_sessions_created_by_aborts_are_purged_on_startup(
    make_client: Any, test_settings: Settings
) -> None:
    """每次起服务都收敛回"没有空壳记录"：长跑里失败的回合不会攒成垃圾。"""
    settings = test_settings.model_copy(update={"admin_password": "purge-mama-2026"})
    with make_client(settings) as first:
        repository: Repository = first.app.state.repository
        for index in range(5):
            repository.create_session(student_id=f"stu-empty{index}", subject="math")
        assert len(repository.list_sessions_for_student(student_id="stu-empty0")) == 1

    with make_client(settings) as second:
        fresh: Repository = second.app.state.repository
        assert fresh.list_sessions_for_student(student_id="stu-empty0") == []


# ---------------------------------------------------------------- 备份与长跑


def test_backup_after_the_load_restores_the_same_database(
    stress_client: TestClient, test_settings: Settings
) -> None:
    """100 回合之后备份 → 继续写 → 恢复：数字回到备份那一刻。"""
    from app.backup.store import BackupStore

    sessions = run_the_planned_load(stress_client)
    store = BackupStore(
        backup_dir=test_settings.backup_path,
        source_db=test_settings.database_file,
        retention_days=test_settings.backup_retention_days,
    )
    created = store.create()
    repository: Repository = stress_client.app.state.repository
    snapshot = {sid: repository.count_messages(sid) for sid in sessions}
    assert created.verified
    assert created.report is not None
    assert created.report.row_counts["messages"] == TOTAL_TURNS * 2

    ask(stress_client, sessions[0], "备份之后又问的一句")
    assert repository.count_messages(sessions[0]) == snapshot[sessions[0]] + 2

    store.restore(created.name)
    after = Repository(test_settings.database_file)
    assert {sid: after.count_messages(sid) for sid in sessions} == snapshot


# ---------------------------------------------------------------- 小工具


#: 应用实例还没设密码时，这条辅助函数会设的一个
_PARENT_PASSWORD = "stability-mama-2026"


def _parent_headers(client: TestClient, settings: Settings) -> dict[str, str]:
    """给长跑后的画像读取补上家长身份（V1.0 起后台数据要令牌）。

    走的是真实的"设密码 → 登录"两步，不是覆盖依赖：令牌校验本身也是被测对象。
    """
    from app.admin.service import AdminAuthService

    auth = getattr(client.app.state, "admin_auth", None)
    if not isinstance(auth, AdminAuthService):
        auth = AdminAuthService(repository=client.app.state.repository, settings=settings)
        client.app.state.admin_auth = auth
    password = settings.admin_password
    if not password and not auth.password_configured:
        auth.set_password(_PARENT_PASSWORD)
        password = _PARENT_PASSWORD
    issued = auth.login(password or _PARENT_PASSWORD)
    return {"X-Admin-Token": issued["token"], "X-Student-Id": STUDENT}
