"""教学状态服务、持久化与并发边界（V0.6.3）。

用真实的临时 SQLite 文件，但**不**碰模型（回合关系判定器换成假实现）。
覆盖 V0.6.3 测试要求里的六件事：新题、追问、控制意图、reset、持久化、
非法 Session、并发边界。
"""

from __future__ import annotations

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app.db.database import Database
from app.db.errors import StorageError, TeachingStateConflictError
from app.db.repository import Repository
from app.db.schema import MIGRATIONS, SCHEMA_VERSION
from app.teaching import (
    HintLevel,
    TeachingDecision,
    TeachingStateService,
    TeachingStateStatus,
    TeachingStrategy,
    TurnRelation,
    TurnRelationClassifier,
    build_decision,
)
from app.teaching.service import build_teaching_state_service


class _StubClassifier(TurnRelationClassifier):
    """固定答案的假判定器。"""

    name = "stub"

    def __init__(self, result: TurnRelation | None = None) -> None:
        self._result = result
        self.calls: list[str] = []

    async def classify(self, message: str) -> TurnRelation | None:
        self.calls.append(message)
        return self._result


class _FakeLLMClient:
    """`build_teaching_state_service()` 只需要它的类型，不会被调用。"""

    provider = "fake"
    model_name = "fake"


@pytest.fixture()
def repo(tmp_path: Path) -> Repository:
    repository = Repository(tmp_path / "teaching.db")
    repository.ensure_ready()
    return repository


@pytest.fixture()
def session_id(repo: Repository) -> str:
    return repo.create_session(student_id="stu-1", subject="math").id


def guided_decision() -> TeachingDecision:
    return build_decision(
        strategy=TeachingStrategy.GUIDED_PROBLEM_SOLVING,
        hint_level=HintLevel.L1_DIRECTION,
        allow_final_answer=False,
        reason_code="question_type:problem_solving",
    )


def direct_decision() -> TeachingDecision:
    return build_decision(
        strategy=TeachingStrategy.DIRECT,
        hint_level=None,
        allow_final_answer=True,
        reason_code="question_type:fact",
    )


def service(repo: Repository, classifier: TurnRelationClassifier) -> TeachingStateService:
    return TeachingStateService(repo, classifier)


def insert_raw(repo: Repository, sql: str, params: tuple[object, ...]) -> StorageError:
    """直接执行一条原始 SQL，返回它触发的存储异常。

    `Database.connect()` 是在**退出上下文时**把 `sqlite3.Error` 包装成
    `StorageError` 的，所以 `pytest.raises` 必须套在 `with` 外面：
    套在里面看到的是还没包装的 `sqlite3.IntegrityError`。
    这里断言包装后的类型，再用 `__cause__` 确认底下真的是约束冲突。
    """
    with pytest.raises(StorageError) as excinfo:
        with repo.database.connect() as connection:
            connection.execute(sql, params)
    return excinfo.value


# ------------------------------------------------------------------ 新题


def test_load_returns_none_before_any_question(repo: Repository, session_id: str) -> None:
    """从没教过就是没有——"没教过"与"教完回到空闲"是两件事。"""
    assert service(repo, _StubClassifier()).load(session_id) is None


def test_begin_question_starts_an_active_state(repo: Repository, session_id: str) -> None:
    state = service(repo, _StubClassifier()).begin_question(
        session_id, decision=guided_decision()
    )
    assert state.status is TeachingStateStatus.ACTIVE
    assert state.is_active is True
    assert state.strategy is TeachingStrategy.GUIDED_PROBLEM_SOLVING
    assert state.hint_level is HintLevel.L1_DIRECTION
    assert state.hint_level_number == 1
    assert state.failed_attempts == 0
    assert state.stuck_count == 0
    assert state.last_evaluation is None
    assert state.updated_at


def test_begin_question_takes_hint_level_from_the_decision(
    repo: Repository, session_id: str
) -> None:
    """状态是决策的落库形态——这一层不重新做策略选择。"""
    state = service(repo, _StubClassifier()).begin_question(
        session_id, decision=direct_decision()
    )
    assert state.strategy is TeachingStrategy.DIRECT
    assert state.hint_level is None


def test_begin_question_links_the_anchor_message(repo: Repository, session_id: str) -> None:
    user_message, _assistant = repo.append_turn(
        session_id=session_id,
        user_content="3x+5=20 怎么做",
        assistant_content="先看两边同时减 5。",
    )
    state = service(repo, _StubClassifier()).begin_question(
        session_id,
        decision=guided_decision(),
        anchor_message_id=user_message.id,
    )
    assert state.anchor_message_id == user_message.id


def test_a_new_question_abandons_the_previous_one(
    repo: Repository, session_id: str
) -> None:
    """一名 Session 同时最多一个活动状态：开新题会把旧的标成放弃。"""
    svc = service(repo, _StubClassifier())
    first = svc.begin_question(session_id, decision=guided_decision())
    second = svc.begin_question(session_id, decision=direct_decision())

    assert second.status is TeachingStateStatus.ACTIVE
    assert second.strategy is TeachingStrategy.DIRECT
    assert repo.get_active_teaching_state(session_id).id == repo.get_latest_teaching_state(
        session_id
    ).id

    with repo.database.connect() as connection:
        rows = connection.execute(
            "SELECT id, status FROM teaching_states WHERE session_id = ? ORDER BY id",
            (session_id,),
        ).fetchall()
    assert [tuple(row) for row in rows] == [
        (1, TeachingStateStatus.ABANDONED.value),
        (2, TeachingStateStatus.ACTIVE.value),
    ]
    assert first.strategy is TeachingStrategy.GUIDED_PROBLEM_SOLVING


def test_states_of_different_sessions_do_not_interfere(repo: Repository) -> None:
    """一个 Session 最多一个活动状态，说的是**同一个** Session。"""
    first_session = repo.create_session(student_id="stu-2", subject="chinese").id
    second_session = repo.create_session(student_id="stu-2", subject="math").id
    svc = service(repo, _StubClassifier())
    first = svc.begin_question(first_session, decision=guided_decision())
    second = svc.begin_question(second_session, decision=direct_decision())
    assert first.status is TeachingStateStatus.ACTIVE
    assert second.status is TeachingStateStatus.ACTIVE
    assert first.session_id != second.session_id


# ------------------------------------------------------------------ reset


def test_reset_moves_active_to_abandoned_then_idle(
    repo: Repository, session_id: str
) -> None:
    svc = service(repo, _StubClassifier())
    svc.begin_question(session_id, decision=guided_decision())
    state = svc.reset(session_id)

    assert state.status is TeachingStateStatus.IDLE
    with repo.database.connect() as connection:
        rows = connection.execute(
            "SELECT status, strategy, hint_level FROM teaching_states "
            "WHERE session_id = ? ORDER BY id",
            (session_id,),
        ).fetchall()
    # 被放弃的那一行留在库里：ACTIVE → ABANDONED → IDLE 是真实发生的两步
    assert [row["status"] for row in rows] == ["ABANDONED", "IDLE"]
    assert rows[0]["strategy"] == "GUIDED_PROBLEM_SOLVING"
    assert rows[0]["hint_level"] == 1
    assert repo.get_active_teaching_state(session_id) is None


def test_reset_is_idempotent(repo: Repository, session_id: str) -> None:
    svc = service(repo, _StubClassifier())
    svc.begin_question(session_id, decision=guided_decision())
    svc.reset(session_id)
    before = repo.get_latest_teaching_state(session_id)
    again = svc.reset(session_id)
    after = repo.get_latest_teaching_state(session_id)

    assert again.status is TeachingStateStatus.IDLE
    assert before.id == after.id, "已经是空闲状态时不该再写一行"


def test_reset_on_a_session_without_state_creates_idle(
    repo: Repository, session_id: str
) -> None:
    """「重置过」本身是一次有意义的动作，值得落一行。"""
    state = service(repo, _StubClassifier()).reset(session_id)
    assert state.status is TeachingStateStatus.IDLE
    assert state.strategy is None
    assert repo.get_latest_teaching_state(session_id).status == "IDLE"


def test_reset_from_a_finished_status_creates_idle(
    repo: Repository, session_id: str
) -> None:
    """SOLVED / ABANDONED 也是"没有活动题"，reset 把它们带回空闲。"""
    repo.push_teaching_state(
        session_id=session_id,
        status=TeachingStateStatus.SOLVED.value,
        strategy="GUIDED_PROBLEM_SOLVING",
        hint_level=1,
    )
    state = service(repo, _StubClassifier()).reset(session_id)
    assert state.status is TeachingStateStatus.IDLE
    with repo.database.connect() as connection:
        rows = connection.execute(
            "SELECT status FROM teaching_states WHERE session_id = ? ORDER BY id",
            (session_id,),
        ).fetchall()
    # SOLVED 行不被改写——它确实解出来了；只在后面补一行 IDLE
    assert [row["status"] for row in rows] == ["SOLVED", "IDLE"]


def test_reset_frees_the_active_slot(repo: Repository, session_id: str) -> None:
    svc = service(repo, _StubClassifier())
    svc.begin_question(session_id, decision=guided_decision())
    svc.reset(session_id)
    fresh = svc.begin_question(session_id, decision=direct_decision())
    assert fresh.status is TeachingStateStatus.ACTIVE
    with repo.database.connect() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM teaching_states WHERE session_id = ? AND status = 'ACTIVE'",
            (session_id,),
        ).fetchone()[0]
    assert count == 1


# ------------------------------------------------------------------ 持久化


def test_state_survives_a_restart(tmp_path: Path) -> None:
    """持久化的落点：换一个 Repository（等价于后端重启）仍然读得到。"""
    path = tmp_path / "restart.db"
    first = Repository(path)
    first.ensure_ready()
    session = first.create_session(student_id="stu-1", subject="math")
    service(first, _StubClassifier()).begin_question(
        session.id, decision=guided_decision()
    )

    second = Repository(path)
    second.ensure_ready()
    state = service(second, _StubClassifier()).load(session.id)
    assert state is not None
    assert state.status is TeachingStateStatus.ACTIVE
    assert state.strategy is TeachingStrategy.GUIDED_PROBLEM_SOLVING
    assert state.hint_level is HintLevel.L1_DIRECTION


# ------------------------------------------------------------------ 并发


def test_concurrent_new_questions_leave_exactly_one_active(
    repo: Repository, session_id: str
) -> None:
    """并发开题不能留下两个活动状态——这是"一名 Session 最多一个"的核心保证。"""

    def push(_index: int) -> None:
        repo.push_teaching_state(
            session_id=session_id,
            status=TeachingStateStatus.ACTIVE.value,
            strategy=TeachingStrategy.GUIDED_PROBLEM_SOLVING.name,
            hint_level=1,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(push, range(4)))

    with repo.database.connect() as connection:
        active = connection.execute(
            "SELECT COUNT(*) FROM teaching_states WHERE session_id = ? AND status = 'ACTIVE'",
            (session_id,),
        ).fetchone()[0]
        total = connection.execute(
            "SELECT COUNT(*) FROM teaching_states WHERE session_id = ?", (session_id,)
        ).fetchone()[0]
    assert active == 1
    assert total == 4, "四次推进都留下了痕迹，只是只有最后一行是活动状态"


def test_concurrent_reset_and_begin_keep_the_invariant(
    repo: Repository, session_id: str
) -> None:
    """一边开题一边重置，仍然只能有一个活动状态。"""

    def work(index: int) -> None:
        if index % 2 == 0:
            repo.push_teaching_state(
                session_id=session_id,
                status=TeachingStateStatus.ACTIVE.value,
                strategy=TeachingStrategy.DIRECT.name,
            )
        else:
            repo.push_teaching_state(
                session_id=session_id, status=TeachingStateStatus.IDLE.value
            )

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(work, range(8)))

    with repo.database.connect() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM teaching_states WHERE session_id = ? AND status = 'ACTIVE'",
            (session_id,),
        ).fetchone()[0]
    assert count <= 1


def test_partial_unique_index_blocks_a_second_active_row(
    repo: Repository, session_id: str
) -> None:
    """绕过仓库直接写也不行——这条不变量由数据库守住。"""
    repo.push_teaching_state(
        session_id=session_id,
        status=TeachingStateStatus.ACTIVE.value,
        strategy=TeachingStrategy.DIRECT.name,
    )
    error = insert_raw(
        repo,
        "INSERT INTO teaching_states "
        "(session_id, status, created_at, updated_at) VALUES (?, 'ACTIVE', 't', 't')",
        (session_id,),
    )
    assert isinstance(error.__cause__, sqlite3.IntegrityError)


def test_unknown_session_is_rejected_by_the_foreign_key(repo: Repository) -> None:
    """非法 Session：数据库直接拒绝，不留下悬空的教学状态。"""
    with pytest.raises(TeachingStateConflictError) as excinfo:
        repo.push_teaching_state(
            session_id="ses-does-not-exist",
            status=TeachingStateStatus.ACTIVE.value,
            strategy=TeachingStrategy.DIRECT.name,
        )
    assert excinfo.value.code == "teaching_state_conflict"
    assert excinfo.value.status_code == 409


def test_service_rejects_an_unknown_session(repo: Repository) -> None:
    with pytest.raises(TeachingStateConflictError):
        service(repo, _StubClassifier()).begin_question(
            "ses-does-not-exist", decision=guided_decision()
        )


# ------------------------------------------------------------------ 回合关系


def test_turn_is_a_new_question_when_nothing_is_active(
    repo: Repository, session_id: str
) -> None:
    """没有"上一题"就谈不上追问——而且不该为此动用判定器。"""
    classifier = _StubClassifier(TurnRelation.FOLLOW_UP)
    relation = asyncio.run(service(repo, classifier).resolve_turn(session_id, "还是不会"))
    assert relation is TurnRelation.NEW_QUESTION
    assert classifier.calls == []


def test_turn_uses_the_classifier_when_a_question_is_active(
    repo: Repository, session_id: str
) -> None:
    svc = service(repo, _StubClassifier(None))
    svc.begin_question(session_id, decision=guided_decision())
    classifier = _StubClassifier(TurnRelation.CONTROL)
    relation = asyncio.run(
        TeachingStateService(repo, classifier).resolve_turn(session_id, "直接告诉我")
    )
    assert relation is TurnRelation.CONTROL
    assert classifier.calls == ["直接告诉我"]


def test_turn_falls_back_to_follow_up_when_undecidable(
    repo: Repository, session_id: str
) -> None:
    """两种误判代价不对等：宁可继续当前题，也不丢掉学生的求助上下文。"""
    svc = service(repo, _StubClassifier(None))
    svc.begin_question(session_id, decision=guided_decision())
    relation = asyncio.run(service(repo, _StubClassifier(None)).resolve_turn(
        session_id, "随便说点什么"
    ))
    assert relation is TurnRelation.FOLLOW_UP


def test_turn_returns_to_new_question_after_reset(
    repo: Repository, session_id: str
) -> None:
    svc = service(repo, _StubClassifier(TurnRelation.FOLLOW_UP))
    svc.begin_question(session_id, decision=guided_decision())
    assert asyncio.run(svc.resolve_turn(session_id, "还是不会")) is TurnRelation.FOLLOW_UP
    svc.reset(session_id)
    assert asyncio.run(svc.resolve_turn(session_id, "还是不会")) is TurnRelation.NEW_QUESTION


# ------------------------------------------------------------------ 数据层结构


def test_teaching_states_table_exists(repo: Repository) -> None:
    assert "teaching_states" in repo.database.table_names()
    assert repo.database.schema_version() == SCHEMA_VERSION == 4  # V0.6.7 起为 v4


@pytest.mark.parametrize("bad_status", ["BOGUS", "active", "SOLVED ", ""])
def test_status_column_is_constrained(repo: Repository, session_id: str, bad_status: str) -> None:
    """直接插一行非法状态——CHECK 必须拦住。"""
    repo.push_teaching_state(
        session_id=session_id,
        status=TeachingStateStatus.IDLE.value,
    )
    error = insert_raw(
        repo,
        "INSERT INTO teaching_states "
        "(session_id, status, created_at, updated_at) VALUES (?, ?, 't', 't')",
        (session_id, bad_status),
    )
    assert isinstance(error.__cause__, sqlite3.IntegrityError)


@pytest.mark.parametrize("bad_level", [-1, 7, 100])
def test_hint_level_column_is_constrained(repo: Repository, session_id: str, bad_level: int) -> None:
    """等级号只能是 0～6——数据库这一层也守着，不只靠 Python 校验。"""
    error = insert_raw(
        repo,
        "INSERT INTO teaching_states "
        "(session_id, status, strategy, hint_level, created_at, updated_at) "
        "VALUES (?, 'ACTIVE', 'DIRECT', ?, 't', 't')",
        (session_id, bad_level),
    )
    assert isinstance(error.__cause__, sqlite3.IntegrityError)


def test_old_database_is_migrated_in_place(tmp_path: Path) -> None:
    """老库（v1）能在原地升到最新版，不需要手工 SQL。"""
    path = tmp_path / "legacy.db"
    database = Database(path)
    with database.connect() as connection:
        for statement in MIGRATIONS[0][1]:
            connection.execute(statement)
        connection.execute("PRAGMA user_version = 1")

    legacy = Repository(path)
    legacy.ensure_ready()
    assert legacy.database.schema_version() == SCHEMA_VERSION == 4  # V0.6.7 起为 v4
    assert "teaching_states" in legacy.database.table_names()

    session = legacy.create_session(student_id="stu-legacy", subject="math")
    state = service(legacy, _StubClassifier()).begin_question(
        session.id, decision=guided_decision()
    )
    assert state.status is TeachingStateStatus.ACTIVE


def test_builder_returns_a_service(repo: Repository) -> None:
    built = build_teaching_state_service(repo, _FakeLLMClient())  # type: ignore[arg-type]
    assert isinstance(built, TeachingStateService)
    assert built.classifier_name == "hybrid"
    assert built.load("ses-nope") is None
