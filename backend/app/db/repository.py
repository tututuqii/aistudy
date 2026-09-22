"""数据访问层（仓库）。

**所有 SQL 都住在这里**——路由层与服务层只调用本模块的方法，不写 SQL
（`00_GLOBAL.md`：不让 SQL 散落在 API 路由中）。

约定：

- 方法都是**同步**的，调用方需要时用 `asyncio.to_thread` 挪到线程池，
  避免阻塞事件循环（本地 SQLite 单次操作是微秒级，但 SSE 长连接期间
  也不该占用事件循环）；
- 返回值一律是不可变 dataclass，不把 `sqlite3.Row` 泄漏给上层；
- 「写一个回合」必须原子：用户消息与 AI 回答在**同一个事务**里落库，
  这样取消或失败时不会留下半条记录。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from app.db.database import Database
from app.db.errors import EmptyMessageError, StorageError
from app.db.schema import (
    ROLE_ASSISTANT,
    ROLE_USER,
    SESSION_ACTIVE,
    SESSION_FINISHED,
)

#: `list_messages` 的默认与最大返回条数。
#: V0.4 不做分页（单次学习的消息量很小），但必须有上界，避免异常数据把前端压垮。
DEFAULT_MESSAGE_LIMIT = 500
MAX_MESSAGE_LIMIT = 2000


def _now() -> str:
    """统一时间格式：带时区的 ISO 8601（毫秒精度）。"""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def new_id(prefix: str) -> str:
    """生成业务 id，形如 `ses-3f0c…`。"""
    return f"{prefix}-{uuid4().hex}"


@dataclass(frozen=True)
class StudentRecord:
    id: str
    display_name: str
    created_at: str


@dataclass(frozen=True)
class SessionRecord:
    id: str
    student_id: str
    subject: str
    title: str
    status: str
    created_at: str
    updated_at: str
    ended_at: str | None

    @property
    def is_active(self) -> bool:
        return self.status == SESSION_ACTIVE


@dataclass(frozen=True)
class MessageRecord:
    id: int
    session_id: str
    role: str
    content: str
    provider: str | None
    created_at: str


_SELECT_STUDENT = (
    "SELECT id, display_name, created_at FROM students WHERE id = ?"
)
_SELECT_SESSION = (
    "SELECT id, student_id, subject, title, status, "
    "created_at, updated_at, ended_at FROM sessions WHERE id = ?"
)
_SELECT_MESSAGE = (
    "SELECT id, session_id, role, content, provider, created_at "
    "FROM messages WHERE id = ?"
)


def _to_student(row: sqlite3.Row) -> StudentRecord:
    return StudentRecord(
        id=row["id"],
        display_name=row["display_name"],
        created_at=row["created_at"],
    )


def _to_session(row: sqlite3.Row) -> SessionRecord:
    return SessionRecord(
        id=row["id"],
        student_id=row["student_id"],
        subject=row["subject"],
        title=row["title"],
        status=row["status"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        ended_at=row["ended_at"],
    )


def _to_message(row: sqlite3.Row) -> MessageRecord:
    return MessageRecord(
        id=row["id"],
        session_id=row["session_id"],
        role=row["role"],
        content=row["content"],
        provider=row["provider"],
        created_at=row["created_at"],
    )


class Repository:
    """学生 / Session / 消息的读写入口。"""

    def __init__(self, path: str | Path) -> None:
        self.database = Database(path)

    def ensure_ready(self) -> None:
        """建表 / 迁移。幂等。"""
        self.database.ensure_ready()

    # ------------------------------------------------------------ 学生

    def ensure_student(self, student_id: str, display_name: str = "") -> StudentRecord:
        """学生不存在就建一条（V0.4 的身份是设备本地匿名标识，没有注册流程）。"""
        with self.database.connect() as connection:
            with connection:
                connection.execute(
                    "INSERT OR IGNORE INTO students (id, display_name, created_at) "
                    "VALUES (?, ?, ?)",
                    (student_id, display_name, _now()),
                )
            row = connection.execute(_SELECT_STUDENT, (student_id,)).fetchone()

        if row is None:  # pragma: no cover - INSERT 之后必然存在
            raise StorageError(
                "学生记录写入后读取不到",
                details={"student_id": student_id},
            )
        return _to_student(row)

    def get_student(self, student_id: str) -> StudentRecord | None:
        with self.database.connect() as connection:
            row = connection.execute(_SELECT_STUDENT, (student_id,)).fetchone()
        return _to_student(row) if row else None

    # ------------------------------------------------------------ Session

    def create_session(
        self, *, student_id: str, subject: str, title: str = ""
    ) -> SessionRecord:
        """创建一个进行中的 Session；学生行不存在时一并建立。"""
        session_id = new_id("ses")
        now = _now()
        with self.database.connect() as connection:
            with connection:
                connection.execute(
                    "INSERT OR IGNORE INTO students (id, display_name, created_at) "
                    "VALUES (?, ?, ?)",
                    (student_id, "", now),
                )
                connection.execute(
                    "INSERT INTO sessions "
                    "(id, student_id, subject, title, status, "
                    " created_at, updated_at, ended_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                    (session_id, student_id, subject, title, SESSION_ACTIVE, now, now),
                )
            row = connection.execute(_SELECT_SESSION, (session_id,)).fetchone()

        if row is None:  # pragma: no cover
            raise StorageError("Session 写入后读取不到", details={"session_id": session_id})
        return _to_session(row)

    def get_session(self, session_id: str) -> SessionRecord | None:
        with self.database.connect() as connection:
            row = connection.execute(_SELECT_SESSION, (session_id,)).fetchone()
        return _to_session(row) if row else None

    def end_session(self, session_id: str) -> SessionRecord | None:
        """把 Session 置为 finished。不存在时返回 `None`。

        只有 `active` 会被改写；重复结束由服务层拦在前面，这里再守一道，
        保证 `ended_at` 不会因为并发重复调用而被刷新。
        """
        now = _now()
        with self.database.connect() as connection:
            with connection:
                connection.execute(
                    "UPDATE sessions SET status = ?, ended_at = ?, updated_at = ? "
                    "WHERE id = ? AND status = ?",
                    (SESSION_FINISHED, now, now, session_id, SESSION_ACTIVE),
                )
            row = connection.execute(_SELECT_SESSION, (session_id,)).fetchone()
        return _to_session(row) if row else None

    def purge_empty_sessions(self) -> int:
        """删除所有「一条消息都没有」的 Session，返回删掉的条数。

        一条消息都没有的 Session 没有任何学习内容：留着只会在数据库里堆一排
        空壳，前端恢复时也只能显示空气泡。所以「0 条记录 = 不存在」——
        这也是 `V0.4` 要求的「不保存空记录」在存储层的落点。

        调用时机是**后端启动时**（`app.main` 的 lifespan），一次性全库清理：
        运行期间短暂存在的空 Session（例如刚创建就遇上模型不可用）会在下次
        重启时被清掉，不需要在写入路径上到处贴删除逻辑。

        没有消息的 Session 不可能有子行，删除不会触发级联。
        `messages` 表的数据不受影响。
        """
        with self.database.connect() as connection:
            with connection:
                cursor = connection.execute(
                    "DELETE FROM sessions WHERE id NOT IN "
                    "(SELECT session_id FROM messages)"
                )
            return int(cursor.rowcount or 0)

    # ------------------------------------------------------------ 消息

    def list_messages(
        self, session_id: str, *, limit: int = DEFAULT_MESSAGE_LIMIT
    ) -> list[MessageRecord]:
        """按时间正序返回某个 Session 的消息（取最近 `limit` 条）。"""
        bounded = max(1, min(int(limit), MAX_MESSAGE_LIMIT))
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT id, session_id, role, content, provider, created_at FROM ("
                "  SELECT id, session_id, role, content, provider, created_at "
                "  FROM messages WHERE session_id = ? ORDER BY id DESC LIMIT ?"
                ") ORDER BY id ASC",
                (session_id, bounded),
            ).fetchall()
        return [_to_message(row) for row in rows]

    def count_messages(self, session_id: str) -> int:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) FROM messages WHERE session_id = ?", (session_id,)
            ).fetchone()
        return int(row[0]) if row else 0

    def append_turn(
        self,
        *,
        session_id: str,
        user_content: str,
        assistant_content: str,
        provider: str | None = None,
    ) -> tuple[MessageRecord, MessageRecord]:
        """把一个完整回合（用户提问 + AI 最终回答）原子写入。

        这是**唯一**写消息的入口，也是「取消 / 失败不制造重复消息」的关键：
        两条消息在同一事务内提交，任何异常都会整段回滚，
        不会出现「只有提问没有回答」的半截记录。

        空白内容（`strip()` 后为空）一律拒绝（`EmptyMessageError`），
        一条消息都不会写进去——「没有内容」不算一条学习记录。
        """
        if not user_content.strip():
            raise EmptyMessageError(
                "提问内容为空白，未写入学习记录",
                details={"session_id": session_id, "role": ROLE_USER},
            )
        if not assistant_content.strip():
            raise EmptyMessageError(
                "回答内容为空白，未写入学习记录",
                details={"session_id": session_id, "role": ROLE_ASSISTANT},
            )

        now = _now()
        with self.database.connect() as connection:
            with connection:
                user_cursor = connection.execute(
                    "INSERT INTO messages "
                    "(session_id, role, content, provider, created_at) "
                    "VALUES (?, ?, ?, NULL, ?)",
                    (session_id, ROLE_USER, user_content, now),
                )
                assistant_cursor = connection.execute(
                    "INSERT INTO messages "
                    "(session_id, role, content, provider, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (session_id, ROLE_ASSISTANT, assistant_content, provider, _now()),
                )
                connection.execute(
                    "UPDATE sessions SET updated_at = ? WHERE id = ?",
                    (now, session_id),
                )

            user_row = connection.execute(
                _SELECT_MESSAGE, (int(user_cursor.lastrowid),)
            ).fetchone()
            assistant_row = connection.execute(
                _SELECT_MESSAGE, (int(assistant_cursor.lastrowid),)
            ).fetchone()

        if user_row is None or assistant_row is None:  # pragma: no cover
            raise StorageError("消息写入后读取不到", details={"session_id": session_id})
        return _to_message(user_row), _to_message(assistant_row)
