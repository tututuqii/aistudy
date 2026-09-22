"""数据访问层（仓库）的自动测试。

只测 `Repository`，不经过 HTTP：这里关心的是 SQL 与事务行为本身，
尤其是「一个回合要么全写要么不写」。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db.errors import EmptyMessageError, StorageError
from app.db.repository import Repository, new_id
from app.db.schema import ROLE_ASSISTANT, ROLE_USER, SESSION_ACTIVE, SESSION_FINISHED


@pytest.fixture()
def repository(tmp_path: Path) -> Repository:
    instance = Repository(tmp_path / "repo.db")
    instance.ensure_ready()
    return instance


@pytest.fixture()
def session_id(repository: Repository) -> str:
    return repository.create_session(student_id="stu-1", subject="math").id


# ------------------------------------------------------------- 学生


def test_ensure_student_creates_then_reuses_the_row(repository: Repository) -> None:
    first = repository.ensure_student("stu-1", display_name="途七")
    second = repository.ensure_student("stu-1", display_name="别的名字")

    assert first.id == second.id
    assert second.display_name == "途七"  # INSERT OR IGNORE 不覆盖已有资料
    assert second.created_at == first.created_at


def test_get_student_returns_none_when_missing(repository: Repository) -> None:
    assert repository.get_student("nobody") is None


def test_create_session_registers_the_student_automatically(
    repository: Repository,
) -> None:
    session = repository.create_session(student_id="stu-new", subject="chinese")

    assert repository.get_student("stu-new") is not None
    assert session.student_id == "stu-new"


# ------------------------------------------------------------- Session


def test_created_session_is_active(repository: Repository) -> None:
    session = repository.create_session(student_id="stu-1", subject="math")

    assert session.status == SESSION_ACTIVE
    assert session.is_active is True
    assert session.subject == "math"
    assert session.ended_at is None
    assert session.created_at == session.updated_at


def test_session_ids_are_unique(repository: Repository) -> None:
    ids = {
        repository.create_session(student_id="stu-1", subject="math").id
        for _ in range(5)
    }

    assert len(ids) == 5


def test_new_id_has_a_readable_prefix() -> None:
    value = new_id("ses")

    assert value.startswith("ses-")
    assert len(value) == len("ses-") + 32


def test_get_session_returns_none_for_unknown_id(repository: Repository) -> None:
    assert repository.get_session("ses-nope") is None


def test_end_session_marks_it_finished(repository: Repository, session_id: str) -> None:
    ended = repository.end_session(session_id)

    assert ended is not None
    assert ended.status == SESSION_FINISHED
    assert ended.ended_at is not None
    assert ended.updated_at >= ended.created_at


def test_end_session_keeps_the_first_end_timestamp(
    repository: Repository, session_id: str
) -> None:
    """重复结束不能刷新 ended_at，否则「本次学习学了多久」就不可信了。"""
    first = repository.end_session(session_id)
    second = repository.end_session(session_id)

    assert first is not None and second is not None
    assert second.ended_at == first.ended_at


def test_end_session_returns_none_for_unknown_id(repository: Repository) -> None:
    assert repository.end_session("ses-nope") is None


# ------------------------------------------------------------- 消息


def test_append_turn_writes_the_question_then_the_answer(
    repository: Repository, session_id: str
) -> None:
    user_message, assistant_message = repository.append_turn(
        session_id=session_id,
        user_content="1+1=?",
        assistant_content="等于 2",
        provider="local",
    )

    assert user_message.role == ROLE_USER
    assert user_message.content == "1+1=?"
    assert user_message.provider is None
    assert assistant_message.role == ROLE_ASSISTANT
    assert assistant_message.content == "等于 2"
    assert assistant_message.provider == "local"
    assert assistant_message.id > user_message.id


def test_append_turn_returns_messages_in_reading_order(
    repository: Repository, session_id: str
) -> None:
    for index in range(3):
        repository.append_turn(
            session_id=session_id,
            user_content=f"问{index}",
            assistant_content=f"答{index}",
            provider="local",
        )

    contents = [message.content for message in repository.list_messages(session_id)]

    assert contents == ["问0", "答0", "问1", "答1", "问2", "答2"]


def test_append_turn_updates_the_session_timestamp(
    repository: Repository, session_id: str
) -> None:
    before = repository.get_session(session_id)
    repository.append_turn(
        session_id=session_id, user_content="问", assistant_content="答"
    )
    after = repository.get_session(session_id)

    assert before is not None and after is not None
    assert after.updated_at >= before.updated_at


def test_append_turn_rolls_back_completely_when_the_answer_cannot_be_stored(
    repository: Repository, session_id: str
) -> None:
    """核心保证：回答写不进去时，提问也不能留在库里。

    否则会出现「只有提问没有回答」的半截历史，重试还会变成重复消息。
    """
    with repository.database.connect() as connection:
        connection.execute(
            "CREATE TRIGGER fail_assistant BEFORE INSERT ON messages "
            "WHEN NEW.role = 'assistant' "
            "BEGIN SELECT RAISE(ABORT, '模拟磁盘故障'); END"
        )

    with pytest.raises(StorageError):
        repository.append_turn(
            session_id=session_id, user_content="问", assistant_content="答"
        )

    assert repository.count_messages(session_id) == 0


def test_append_turn_rejects_an_unknown_session(repository: Repository) -> None:
    with pytest.raises(StorageError):
        repository.append_turn(
            session_id="ses-nope", user_content="问", assistant_content="答"
        )


def test_count_messages_starts_at_zero(repository: Repository, session_id: str) -> None:
    assert repository.count_messages(session_id) == 0


def test_messages_do_not_leak_between_sessions(repository: Repository) -> None:
    math = repository.create_session(student_id="stu-1", subject="math").id
    chinese = repository.create_session(student_id="stu-1", subject="chinese").id

    repository.append_turn(session_id=math, user_content="数学问题", assistant_content="数学回答")
    repository.append_turn(
        session_id=chinese, user_content="语文问题", assistant_content="语文回答"
    )

    math_contents = [m.content for m in repository.list_messages(math)]
    chinese_contents = [m.content for m in repository.list_messages(chinese)]

    assert math_contents == ["数学问题", "数学回答"]
    assert chinese_contents == ["语文问题", "语文回答"]


def test_list_messages_keeps_the_most_recent_within_the_limit(
    repository: Repository, session_id: str
) -> None:
    """超出上限时保留最近的 N 条，且仍按时间正序返回（方便直接渲染）。"""
    for index in range(5):
        repository.append_turn(
            session_id=session_id,
            user_content=f"问{index}",
            assistant_content=f"答{index}",
        )

    messages = repository.list_messages(session_id, limit=3)

    assert [m.content for m in messages] == ["答3", "问4", "答4"]


def test_list_messages_clamps_absurd_limits(repository: Repository, session_id: str) -> None:
    repository.append_turn(
        session_id=session_id, user_content="问", assistant_content="答"
    )

    assert len(repository.list_messages(session_id, limit=0)) == 1
    assert len(repository.list_messages(session_id, limit=10**9)) == 2


def test_messages_are_cascaded_when_the_session_is_deleted(
    repository: Repository, session_id: str
) -> None:
    repository.append_turn(
        session_id=session_id, user_content="问", assistant_content="答"
    )

    with repository.database.connect() as connection:
        with connection:
            connection.execute("DELETE FROM sessions WHERE id = ?", (session_id,))

    assert repository.count_messages(session_id) == 0


def test_message_timestamps_are_timezone_aware(repository: Repository, session_id: str) -> None:
    user_message, _ = repository.append_turn(
        session_id=session_id, user_content="问", assistant_content="答"
    )

    assert user_message.created_at.endswith("+00:00")


def test_messages_can_be_read_from_a_fresh_repository_instance(tmp_path: Path) -> None:
    """等价于「后端重启」：换一个 Repository 实例读同一个文件。"""
    path = tmp_path / "persist.db"
    first = Repository(path)
    first.ensure_ready()
    session = first.create_session(student_id="stu-1", subject="math")
    first.append_turn(
        session_id=session.id, user_content="重启前的问题", assistant_content="重启前的回答"
    )

    second = Repository(path)
    second.ensure_ready()
    messages = second.list_messages(session.id)

    assert [m.content for m in messages] == ["重启前的问题", "重启前的回答"]


def test_corrupt_database_file_raises_a_structured_error(tmp_path: Path) -> None:
    """文件不是合法数据库时给出结构化错误。"""
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"this is definitely not a sqlite file" * 10)

    with pytest.raises(StorageError):
        Repository(broken).ensure_ready()


def test_sqlite_row_is_not_leaked_to_callers(repository: Repository, session_id: str) -> None:
    """返回类型必须是 dataclass，不能把 sqlite3.Row 漏给上层。"""
    messages = repository.list_messages(session_id)

    assert all(not isinstance(message, sqlite3.Row) for message in messages)


# ------------------------------------------------------------- 空白内容不落库

#: 看起来有字符、其实什么都没说的内容
BLANK_CONTENTS: tuple[str, ...] = ("", " ", "\n", "\t", "   ", "\n\n\n", " \t\n ")


@pytest.mark.parametrize("blank", BLANK_CONTENTS)
def test_append_turn_rejects_a_blank_question(
    repository: Repository, session_id: str, blank: str
) -> None:
    """提问是空白 → 整段拒绝，连回答也不写。"""
    with pytest.raises(EmptyMessageError) as excinfo:
        repository.append_turn(
            session_id=session_id,
            user_content=blank,
            assistant_content="正常的回答",
            provider="local",
        )

    assert excinfo.value.code == "empty_message"
    assert excinfo.value.status_code == 422
    assert excinfo.value.details["role"] == ROLE_USER
    assert repository.count_messages(session_id) == 0


@pytest.mark.parametrize("blank", BLANK_CONTENTS)
def test_append_turn_rejects_a_blank_answer(
    repository: Repository, session_id: str, blank: str
) -> None:
    """回答是空白 → 整段拒绝。

    这是「0 条内容不保存」的最后一道守卫：即使某个调用方忘了先判空，
    也不会在学习记录里留下一条看不见的空消息。
    """
    with pytest.raises(EmptyMessageError) as excinfo:
        repository.append_turn(
            session_id=session_id,
            user_content="正常的问题",
            assistant_content=blank,
            provider="local",
        )

    assert excinfo.value.code == "empty_message"
    assert excinfo.value.details["role"] == ROLE_ASSISTANT
    assert repository.count_messages(session_id) == 0


def test_append_turn_accepts_content_that_is_only_padded(
    repository: Repository, session_id: str
) -> None:
    """首尾有空白但正文非空的内容是正常的，必须照写。"""
    repository.append_turn(
        session_id=session_id,
        user_content="  勾股定理是什么  ",
        assistant_content="\n 直角三角形两直角边平方和等于斜边平方 \n",
        provider="local",
    )

    messages = repository.list_messages(session_id)
    assert [message.role for message in messages] == [ROLE_USER, ROLE_ASSISTANT]
    assert messages[0].content.strip() == "勾股定理是什么"
    assert messages[1].content.strip().startswith("直角三角形")


# ------------------------------------------------------------- 空 Session 清理


def test_purge_removes_only_sessions_without_messages(repository: Repository) -> None:
    """0 条消息的 Session 全删；有消息的一条都不能碰。"""
    empty_one = repository.create_session(student_id="stu-1", subject="math").id
    empty_two = repository.create_session(student_id="stu-2", subject="english").id
    kept = repository.create_session(student_id="stu-1", subject="chinese").id
    repository.append_turn(
        session_id=kept,
        user_content="勾股定理是什么",
        assistant_content="直角三角形两条直角边平方和等于斜边平方",
        provider="local",
    )

    removed = repository.purge_empty_sessions()

    assert removed == 2
    assert repository.get_session(empty_one) is None
    assert repository.get_session(empty_two) is None
    assert repository.get_session(kept) is not None
    assert repository.count_messages(kept) == 2


def test_purge_also_removes_finished_empty_sessions(repository: Repository) -> None:
    """结束过的空 Session 同样没有保留价值。"""
    ended_empty = repository.create_session(student_id="stu-1", subject="math").id
    repository.end_session(ended_empty)

    assert repository.purge_empty_sessions() == 1
    assert repository.get_session(ended_empty) is None


def test_purge_is_idempotent(repository: Repository) -> None:
    repository.create_session(student_id="stu-1", subject="math")

    assert repository.purge_empty_sessions() == 1
    assert repository.purge_empty_sessions() == 0


def test_purge_keeps_every_existing_message(repository: Repository) -> None:
    """清理的是空 Session，既有消息一条都不能少。"""
    kept = repository.create_session(student_id="stu-1", subject="math").id
    created = repository.append_turn(
        session_id=kept,
        user_content="问题",
        assistant_content="回答",
        provider="local",
    )

    assert repository.purge_empty_sessions() == 0
    assert [message.id for message in repository.list_messages(kept)] == [
        created[0].id,
        created[1].id,
    ]
