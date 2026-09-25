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
from app.db.errors import EmptyMessageError, StorageError, TeachingStateConflictError
from app.db.schema import (
    MISTAKE_STAGE_ABANDONED,
    MISTAKE_STAGE_AWAITING_IMAGE,
    MISTAKE_STAGE_SOLVED,
    ROLE_ASSISTANT,
    ROLE_USER,
    SESSION_ACTIVE,
    SESSION_FINISHED,
    TEACHING_STATE_ABANDONED,
    TEACHING_STATE_ACTIVE,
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


def _safe_rollback(connection: sqlite3.Connection) -> None:
    """尽力回滚。事务已经结束（例如被 SQLite 自动回滚）时什么都不做。

    回滚本身失败绝不能盖掉**真正**的那个异常——那才是调用方需要看到的。
    """
    try:
        connection.execute("ROLLBACK")
    except sqlite3.Error:  # pragma: no cover - 事务已不存在
        pass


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
    # --- 教学元数据（V0.6.6，迁移 v3 加的列） ---------------------------
    #: 这一轮问题的分类结果（`app.classifier.taxonomy.QUESTION_TYPES` 的取值）。
    #: 追问不重新分类，因此只有开题的那一轮有值。
    question_type: str | None = None
    #: 产生这条回答的教学策略（`TeachingStrategy` 成员名）
    teaching_strategy: str | None = None
    #: 产生这条回答时的提示等级号（0～6）
    hint_level: int | None = None
    #: 当时是否允许给出最终答案。SQLite 里存 0/1，这里还原成布尔
    allow_final_answer: bool | None = None


@dataclass(frozen=True)
class MessageMetadata:
    """一个回合附带的**回合级**教学元数据（V0.6.6）。

    四项都是可空的，且**提问与回答两行写同一份**：它们是"这一轮是怎么答的"
    这一件事的属性，不属于某一行。这样单看任意一行都能还原当时的教学决策，
    不必把两行 join 起来才看得懂。

    都为空时等于"没有元数据"（例如没带 session 的问答，或教学链路降级了）。
    """

    question_type: str | None = None
    teaching_strategy: str | None = None
    hint_level: int | None = None
    allow_final_answer: bool | None = None

    def as_insert_values(self) -> tuple[str | None, str | None, int | None, int | None]:
        """转成可以直接绑进 SQL 的四元组（布尔写成 0/1）。"""
        return (
            self.question_type,
            self.teaching_strategy,
            self.hint_level,
            None if self.allow_final_answer is None else int(self.allow_final_answer),
        )


@dataclass(frozen=True)
class TeachingStateWrite:
    """要推进到的一行教学状态（V0.6.6）。

    只描述"这一行长什么样"，不含 id 与时间戳——那些由数据层填。
    """

    status: str
    strategy: str | None = None
    #: 锚定的那条**用户消息** id。为 `None` 时表示"锚定本回合的提问"
    #: （只有 `append_turn_with_state` 能这样解释：它手上正好有那条消息的 id；
    #: `push_teaching_state` 拿到 `None` 就是真的没有锚点）。
    anchor_message_id: int | None = None
    hint_level: int | None = None
    failed_attempts: int = 0
    stuck_count: int = 0
    last_evaluation: str | None = None


@dataclass(frozen=True)
class LearningEventRecord:
    """一行学习事件（V0.9）。

    这是**数据层的形状**：`hint_level` 是裸等级号、`success` 是 0/1 映射来的
    布尔或 None，科目与知识点都是字符串。把它翻译成画像口径是 `app.profile`
    的事——数据层不认识枚举。
    """

    id: str
    student_id: str
    session_id: str | None
    subject: str | None
    knowledge_point: str | None
    event_type: str
    hint_level: int | None
    success: bool | None
    duration_ms: int
    dedup_key: str
    created_at: str


@dataclass(frozen=True)
class MistakeRecord:
    """一行错题长期记录（V0.9）。

    只存文字与判定，**不存图片**：画像要的是"哪个知识点、什么错误类型、
    最后自己订正对了没有"，不是原始像素。
    """

    id: str
    workflow_id: str
    student_id: str
    session_id: str | None
    subject: str | None
    knowledge_point: str | None
    error_type: str | None
    question_text: str | None
    hint_level: int | None
    final_correct: bool | None
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class TeachingStateRecord:
    """一行教学状态（V0.6.3）。

    这是**数据层的形状**：`hint_level` 是等级号（0～6）、`strategy` 是枚举成员名，
    都还是裸值。把它们翻译成教学契约里的枚举是 `app.teaching` 的事——
    数据层不认识枚举，也就不会因为词表变化而需要迁移。
    """

    id: int
    session_id: str
    status: str
    strategy: str | None
    anchor_message_id: int | None
    hint_level: int | None
    failed_attempts: int
    stuck_count: int
    last_evaluation: str | None
    created_at: str
    updated_at: str

    @property
    def is_active(self) -> bool:
        return self.status == TEACHING_STATE_ACTIVE


@dataclass(frozen=True)
class MistakeWorkflowWrite:
    """要写进 `mistake_workflows` 的那一行（V0.6.7）。

    与 `TeachingStateWrite` 同一个思路：只描述"这一行长什么样"，不含 id 与时间戳。

    语义上是**全量覆盖**而不是打补丁——工作流字段不多，每次迁移都会把它们
    一并定下来；留一个"哪些字段要改"的模糊语义，只会让某次忘记传的字段
    被悄悄清空。
    """

    stage: str
    image_name: str | None = None
    image_mime_type: str | None = None
    image_byte_size: int | None = None
    image_width: int | None = None
    image_height: int | None = None
    extraction_json: str | None = None
    selected_index: int | None = None
    confirmed: bool = False
    last_error: str | None = None


@dataclass(frozen=True)
class MistakeWorkflowRecord:
    """一行错题分析（V0.6.7）。

    这是**数据层的形状**：`stage` 是裸字符串、`extraction_json` 是原始 JSON 文本。
    把它们翻译成领域契约对象（枚举 + `ExtractionResult`）是 `app.mistake` 的事——
    数据层不认识枚举与识别结果类型，也就不会因为词表变化而需要迁移。
    """

    id: str
    session_id: str
    stage: str
    image_name: str | None
    image_mime_type: str | None
    image_byte_size: int | None
    image_width: int | None
    image_height: int | None
    extraction_json: str | None
    selected_index: int | None
    confirmed: bool
    last_error: str | None
    created_at: str
    updated_at: str


_SELECT_STUDENT = (
    "SELECT id, display_name, created_at FROM students WHERE id = ?"
)
_SELECT_SESSION = (
    "SELECT id, student_id, subject, title, status, "
    "created_at, updated_at, ended_at FROM sessions WHERE id = ?"
)
#: 消息的列清单只有一份：`_SELECT_MESSAGE` / `list_messages` / `RETURNING` 都用它，
#: 漏一列就会让元数据静默变成 None（V0.6.6 加列时就是这么统一起来的）。
_MESSAGE_COLUMNS = (
    "id, session_id, role, content, provider, created_at, "
    "question_type, teaching_strategy, hint_level, allow_final_answer"
)
_SELECT_MESSAGE = f"SELECT {_MESSAGE_COLUMNS} FROM messages WHERE id = ?"
_TEACHING_STATE_COLUMNS = (
    "id, session_id, status, strategy, anchor_message_id, hint_level, "
    "failed_attempts, stuck_count, last_evaluation, created_at, updated_at"
)
_SELECT_TEACHING_STATE = (
    f"SELECT {_TEACHING_STATE_COLUMNS} FROM teaching_states WHERE id = ?"
)
_SELECT_LATEST_TEACHING_STATE = (
    f"SELECT {_TEACHING_STATE_COLUMNS} FROM teaching_states "
    "WHERE session_id = ? ORDER BY id DESC LIMIT 1"
)
#: 错题工作流的列清单同样只有一份：查询、`RETURNING` 都用它，
#: 漏一列就会让某个字段静默变成 None。
_MISTAKE_WORKFLOW_COLUMNS = (
    "id, session_id, stage, image_name, image_mime_type, image_byte_size, "
    "image_width, image_height, extraction_json, selected_index, confirmed, "
    "last_error, created_at, updated_at"
)
_SELECT_MISTAKE_WORKFLOW = (
    f"SELECT {_MISTAKE_WORKFLOW_COLUMNS} FROM mistake_workflows WHERE id = ?"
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


def _to_learning_event(row: sqlite3.Row) -> LearningEventRecord:
    success = row["success"]
    return LearningEventRecord(
        id=row["id"],
        student_id=row["student_id"],
        session_id=row["session_id"],
        subject=row["subject"],
        knowledge_point=row["knowledge_point"],
        event_type=row["event_type"],
        hint_level=row["hint_level"],
        success=None if success is None else bool(success),
        duration_ms=int(row["duration_ms"] or 0),
        dedup_key=row["dedup_key"],
        created_at=row["created_at"],
    )


def _to_mistake(row: sqlite3.Row) -> MistakeRecord:
    final_correct = row["final_correct"]
    return MistakeRecord(
        id=row["id"],
        workflow_id=row["workflow_id"],
        student_id=row["student_id"],
        session_id=row["session_id"],
        subject=row["subject"],
        knowledge_point=row["knowledge_point"],
        error_type=row["error_type"],
        question_text=row["question_text"],
        hint_level=row["hint_level"],
        final_correct=None if final_correct is None else bool(final_correct),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _to_message(row: sqlite3.Row) -> MessageRecord:
    raw_flag = row["allow_final_answer"]
    return MessageRecord(
        id=row["id"],
        session_id=row["session_id"],
        role=row["role"],
        content=row["content"],
        provider=row["provider"],
        created_at=row["created_at"],
        question_type=row["question_type"],
        teaching_strategy=row["teaching_strategy"],
        hint_level=row["hint_level"],
        # 只接受 0/1；其余（NULL、历史行上的怪值）一律当作"没有这一项"
        allow_final_answer=None if raw_flag is None else bool(raw_flag),
    )


def _to_teaching_state(row: sqlite3.Row) -> TeachingStateRecord:
    return TeachingStateRecord(
        id=row["id"],
        session_id=row["session_id"],
        status=row["status"],
        strategy=row["strategy"],
        anchor_message_id=row["anchor_message_id"],
        hint_level=row["hint_level"],
        failed_attempts=row["failed_attempts"],
        stuck_count=row["stuck_count"],
        last_evaluation=row["last_evaluation"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _to_mistake_workflow(row: sqlite3.Row) -> MistakeWorkflowRecord:
    """把一行 `mistake_workflows` 翻成 dataclass。

    `confirmed` 在 SQLite 里是 0/1，这里还原成布尔——上层不应该知道
    "SQLite 没有布尔类型"这件事。
    """
    return MistakeWorkflowRecord(
        id=row["id"],
        session_id=row["session_id"],
        stage=row["stage"],
        image_name=row["image_name"],
        image_mime_type=row["image_mime_type"],
        image_byte_size=row["image_byte_size"],
        image_width=row["image_width"],
        image_height=row["image_height"],
        extraction_json=row["extraction_json"],
        selected_index=row["selected_index"],
        confirmed=bool(row["confirmed"]),
        last_error=row["last_error"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _validate_turn(session_id: str, user_content: str, assistant_content: str) -> None:
    """一个回合的两条正文都不能是空白。"""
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


def _insert_message(
    connection: sqlite3.Connection,
    *,
    session_id: str,
    role: str,
    content: str,
    provider: str | None,
    metadata: MessageMetadata | None,
    created_at: str,
) -> int:
    """插一行消息，返回自增 id。元数据两项都写同一份（回合级）。"""
    question_type, strategy, hint_level, allow_final_answer = (
        metadata.as_insert_values() if metadata is not None else (None, None, None, None)
    )
    cursor = connection.execute(
        "INSERT INTO messages "
        "(session_id, role, content, provider, created_at, "
        " question_type, teaching_strategy, hint_level, allow_final_answer) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            session_id,
            role,
            content,
            provider,
            created_at,
            question_type,
            strategy,
            hint_level,
            allow_final_answer,
        ),
    )
    return int(cursor.lastrowid or 0)


def _write_teaching_state(
    connection: sqlite3.Connection,
    *,
    session_id: str,
    state: TeachingStateWrite,
    now: str,
    anchor_message_id: int | None,
) -> TeachingStateRecord:
    """在**已有事务内**把教学状态推进一行。

    先把该 Session 当前的 ACTIVE 行终结为 ABANDONED，再插入新行——
    于是"一个 Session 同时最多一个活动教学状态"由写锁与部分唯一索引共同保证。
    调用方负责事务边界与错误翻译。
    """
    connection.execute(
        "UPDATE teaching_states SET status = ?, updated_at = ? "
        "WHERE session_id = ? AND status = ?",
        (TEACHING_STATE_ABANDONED, now, session_id, TEACHING_STATE_ACTIVE),
    )
    cursor = connection.execute(
        "INSERT INTO teaching_states "
        "(session_id, status, strategy, anchor_message_id, hint_level, "
        " failed_attempts, stuck_count, last_evaluation, "
        " created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            session_id,
            state.status,
            state.strategy,
            anchor_message_id,
            state.hint_level,
            state.failed_attempts,
            state.stuck_count,
            state.last_evaluation,
            now,
            now,
        ),
    )
    state_id = int(cursor.lastrowid or 0)
    row = connection.execute(_SELECT_TEACHING_STATE, (state_id,)).fetchone()
    if row is None:  # pragma: no cover - INSERT 之后必然存在
        raise StorageError(
            "教学状态写入后读取不到",
            details={"session_id": session_id, "state_id": state_id},
        )
    return _to_teaching_state(row)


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
                f"SELECT {_MESSAGE_COLUMNS} FROM ("
                f"  SELECT {_MESSAGE_COLUMNS} "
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
        metadata: MessageMetadata | None = None,
    ) -> tuple[MessageRecord, MessageRecord]:
        """把一个完整回合（用户提问 + AI 最终回答）原子写入。

        这是**唯一**写消息的入口，也是「取消 / 失败不制造重复消息」的关键：
        两条消息在同一事务内提交，任何异常都会整段回滚，
        不会出现「只有提问没有回答」的半截记录。

        空白内容（`strip()` 后为空）一律拒绝（`EmptyMessageError`），
        一条消息都不会写进去——「没有内容」不算一条学习记录。

        `metadata`（V0.6.6）是这一轮的**教学元数据**，两行写同一份；
        传 `None` 表示没有元数据（例如没带 session 的问答）。
        """
        _validate_turn(session_id, user_content, assistant_content)

        now = _now()
        with self.database.connect() as connection:
            with connection:
                user_id = _insert_message(
                    connection,
                    session_id=session_id,
                    role=ROLE_USER,
                    content=user_content,
                    provider=None,
                    metadata=metadata,
                    created_at=now,
                )
                assistant_id = _insert_message(
                    connection,
                    session_id=session_id,
                    role=ROLE_ASSISTANT,
                    content=assistant_content,
                    provider=provider,
                    metadata=metadata,
                    created_at=_now(),
                )
                connection.execute(
                    "UPDATE sessions SET updated_at = ? WHERE id = ?",
                    (now, session_id),
                )

            user_row = connection.execute(_SELECT_MESSAGE, (user_id,)).fetchone()
            assistant_row = connection.execute(
                _SELECT_MESSAGE, (assistant_id,)
            ).fetchone()

        if user_row is None or assistant_row is None:  # pragma: no cover
            raise StorageError("消息写入后读取不到", details={"session_id": session_id})
        return _to_message(user_row), _to_message(assistant_row)

    def append_turn_with_state(
        self,
        *,
        session_id: str,
        user_content: str,
        assistant_content: str,
        provider: str | None = None,
        metadata: MessageMetadata | None = None,
        state: TeachingStateWrite | None = None,
    ) -> tuple[MessageRecord, MessageRecord, TeachingStateRecord | None]:
        """把「这一回合的消息」与「推进后的教学状态」在**同一个事务**里落库。

        V0.6.6 专门为聊天链路加的方法，解决的是"半更新"问题：如果先写消息、
        再单独写教学状态，第二步失败就会留下「消息已落库、教学状态却没推进」的
        不一致（下一轮会以为这道题还没开始）。这里两条写入共用一个
        `BEGIN IMMEDIATE` 事务，要么都成功，要么都不生效。

        `state.anchor_message_id` 为 `None` 时**锚定本回合的提问**——只有本方法
        能这样解释，因为只有它手上正好有那条消息的 id。

        **只有写教学状态那一步**的约束冲突（同一个 Session 出现第二行 ACTIVE）
        才转成 `TeachingStateConflictError`；消息插入自身失败（例如磁盘故障）
        保持原样上抛，由上层翻译成 `storage_error`——把两者混为一谈会让
        "消息没存上"被报成"教学状态冲突"，误导排查方向。
        """
        _validate_turn(session_id, user_content, assistant_content)

        now = _now()
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                user_id = _insert_message(
                    connection,
                    session_id=session_id,
                    role=ROLE_USER,
                    content=user_content,
                    provider=None,
                    metadata=metadata,
                    created_at=now,
                )
                assistant_id = _insert_message(
                    connection,
                    session_id=session_id,
                    role=ROLE_ASSISTANT,
                    content=assistant_content,
                    provider=provider,
                    metadata=metadata,
                    created_at=_now(),
                )
                connection.execute(
                    "UPDATE sessions SET updated_at = ? WHERE id = ?",
                    (now, session_id),
                )

                state_record: TeachingStateRecord | None = None
                if state is not None:
                    anchor = state.anchor_message_id
                    if anchor is None:
                        anchor = user_id
                    try:
                        state_record = _write_teaching_state(
                            connection,
                            session_id=session_id,
                            state=state,
                            now=now,
                            anchor_message_id=anchor,
                        )
                    except sqlite3.IntegrityError as exc:
                        raise TeachingStateConflictError(
                            "教学状态写入冲突，请重试",
                            details={
                                "session_id": session_id,
                                "status": state.status,
                                "reason": str(exc),
                            },
                        ) from exc

                user_row = connection.execute(_SELECT_MESSAGE, (user_id,)).fetchone()
                assistant_row = connection.execute(
                    _SELECT_MESSAGE, (assistant_id,)
                ).fetchone()
                connection.execute("COMMIT")
            except Exception:
                _safe_rollback(connection)
                raise

        if user_row is None or assistant_row is None:  # pragma: no cover
            raise StorageError("消息写入后读取不到", details={"session_id": session_id})
        return _to_message(user_row), _to_message(assistant_row), state_record

    # ------------------------------------------------------------ 学习画像（V0.9）

    def record_learning_event(self, event: LearningEventRecord) -> bool:
        """写入一条学习事件。**幂等**：`dedup_key` 撞了就什么都不做。

        返回是否真的写入（`False` = 这条事件已经记过）。所有画像写入都走这里，
        所以"重复的 SSE done / 重放同一回合 / 重试"都不会造成重复统计。
        """
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO learning_events (
                    id, student_id, session_id, subject, knowledge_point,
                    event_type, hint_level, success, duration_ms, dedup_key,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.id,
                    event.student_id,
                    event.session_id,
                    event.subject,
                    event.knowledge_point,
                    event.event_type,
                    event.hint_level,
                    None if event.success is None else int(event.success),
                    event.duration_ms,
                    event.dedup_key,
                    event.created_at,
                ),
            )
            connection.commit()
            return cursor.rowcount > 0

    def latest_knowledge_point(self, session_id: str) -> str | None:
        """本会话最近一条**带知识点**的记录里的知识点。

        用途（V0.9）：续问不跑分类器（沿用当前教学状态），事件因此没有题型；
        但"这一轮仍在讲同一道题"，知识点应当继承——否则薄弱知识点全落进
        「未标注」，家长看到的画像就糊了。这里只做一次确定性查询，不猜。
        """
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT knowledge_point FROM learning_events"
                " WHERE session_id = ? AND knowledge_point IS NOT NULL"
                " ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        return None if row is None else str(row["knowledge_point"])

    def list_learning_events(
        self,
        *,
        student_id: str,
        since: str | None = None,
        until: str | None = None,
    ) -> list[LearningEventRecord]:
        """按学生取事件（可选时间窗）。时间序返回，Dashboard 的全部数字都从它来。"""
        sql = "SELECT * FROM learning_events WHERE student_id = ?"
        params: list[object] = [student_id]
        if since is not None:
            sql += " AND created_at >= ?"
            params.append(since)
        if until is not None:
            sql += " AND created_at < ?"
            params.append(until)
        sql += " ORDER BY created_at, id"
        with self.database.connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        return [_to_learning_event(row) for row in rows]

    def ensure_knowledge_point(
        self, *, point_id: str, name: str, subject: str | None
    ) -> None:
        """登记一个知识点（幂等）。词表随使用增长，不预置大表。"""
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO knowledge_points (id, name, subject, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (point_id, name, subject, _now()),
            )
            connection.commit()

    def list_knowledge_points(self) -> list[tuple[str, str, str | None]]:
        """知识点词表（id, name, subject），按科目与名称排序。"""
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT id, name, subject FROM knowledge_points"
                " ORDER BY subject, name"
            ).fetchall()
        return [(row["id"], row["name"], row["subject"]) for row in rows]

    def record_mistake(
        self,
        *,
        mistake_id: str,
        workflow_id: str,
        student_id: str,
        knowledge_point: str | None,
        error_type: str | None,
        question_text: str | None,
        session_id: str | None = None,
        subject: str | None = None,
    ) -> bool:
        """登记一次错题（一次工作流一行，`workflow_id` 唯一）。幂等。"""
        now = _now()
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO mistakes (
                    id, workflow_id, student_id, session_id, subject,
                    knowledge_point, error_type, question_text, hint_level,
                    final_correct, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)
                """,
                (
                    mistake_id,
                    workflow_id,
                    student_id,
                    session_id,
                    subject,
                    knowledge_point,
                    error_type,
                    question_text,
                    now,
                    now,
                ),
            )
            connection.commit()
            return cursor.rowcount > 0

    def finish_mistake(
        self,
        *,
        workflow_id: str,
        final_correct: bool,
        hint_level: int | None = None,
    ) -> bool:
        """回填订正结果。**幂等**：已经有结果的错题不会被改写。

        "订正过两次"不应该把第一次的结果覆盖掉——画像记的是"这道题最终
        自己弄明白了没有"，第一次判定就是答案。
        """
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE mistakes
                   SET final_correct = ?, hint_level = COALESCE(?, hint_level),
                       updated_at = ?
                 WHERE workflow_id = ? AND final_correct IS NULL
                """,
                (
                    int(final_correct),
                    hint_level,
                    _now(),
                    workflow_id,
                ),
            )
            connection.commit()
            return cursor.rowcount > 0

    def list_mistakes(self, *, student_id: str) -> list[MistakeRecord]:
        """按学生取错题记录（时间倒序）。"""
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM mistakes WHERE student_id = ?"
                " ORDER BY created_at DESC, id",
                (student_id,),
            ).fetchall()
        return [_to_mistake(row) for row in rows]

    def list_sessions_for_student(
        self, *, student_id: str, limit: int = 20
    ) -> list[SessionRecord]:
        """最近的学习记录（家长后台的"次级查看"入口用）。"""
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM sessions WHERE student_id = ?"
                " ORDER BY created_at DESC, id DESC LIMIT ?",
                (student_id, max(1, int(limit))),
            ).fetchall()
        return [_to_session(row) for row in rows]

    # ------------------------------------------------------------ 教学状态

    def get_latest_teaching_state(self, session_id: str) -> TeachingStateRecord | None:
        """该 Session 最新的一条教学状态；从未推进过则为 `None`。

        "当前状态"就是最新一行——这张表是状态流水，不是"一行一个 Session"。
        """
        with self.database.connect() as connection:
            row = connection.execute(
                _SELECT_LATEST_TEACHING_STATE, (session_id,)
            ).fetchone()
        return _to_teaching_state(row) if row else None

    def get_active_teaching_state(self, session_id: str) -> TeachingStateRecord | None:
        """该 Session 当前的活动（ACTIVE）教学状态；没有则为 `None`。

        唯一索引保证最多一行，所以这里不必再挑一个"最新的"。
        """
        with self.database.connect() as connection:
            row = connection.execute(
                f"SELECT {_TEACHING_STATE_COLUMNS} FROM teaching_states "
                "WHERE session_id = ? AND status = ? ORDER BY id DESC LIMIT 1",
                (session_id, TEACHING_STATE_ACTIVE),
            ).fetchone()
        return _to_teaching_state(row) if row else None

    def push_teaching_state(
        self,
        *,
        session_id: str,
        status: str,
        strategy: str | None = None,
        anchor_message_id: int | None = None,
        hint_level: int | None = None,
        failed_attempts: int = 0,
        stuck_count: int = 0,
        last_evaluation: str | None = None,
    ) -> TeachingStateRecord:
        """把教学状态推进一行新记录。**这是唯一写教学状态的入口**。

        整个操作在一个 `BEGIN IMMEDIATE` 事务里完成：先把该 Session 当前的
        ACTIVE 行终结为 ABANDONED，再插入新行。于是"一个 Session 同时最多
        一个活动教学状态"由两件事共同保证：

        - 写锁（`BEGIN IMMEDIATE` + `busy_timeout`）把并发的推进排成队，
          后到的那个看到的是前一个已经写好的结果；
        - `teaching_states` 上的部分唯一索引兜住任何绕过本方法的写入。

        为什么是"终结旧的 + 插新的"而不是原地改：`ACTIVE → ABANDONED → IDLE`
        是 reset 的真实语义，留在库里可以直接查出来「这道题被放弃过」。
        推进到 ACTIVE 时同理——上一题会被标成 ABANDONED，而不是悄悄消失。

        约束冲突（同一个 Session 出现第二行 ACTIVE、或 `anchor_message_id`
        指向不存在的消息）转成 `TeachingStateConflictError`，不往外抛裸的
        `sqlite3.IntegrityError`。
        """
        now = _now()
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = _write_teaching_state(
                    connection,
                    session_id=session_id,
                    state=TeachingStateWrite(
                        status=status,
                        strategy=strategy,
                        anchor_message_id=anchor_message_id,
                        hint_level=hint_level,
                        failed_attempts=failed_attempts,
                        stuck_count=stuck_count,
                        last_evaluation=last_evaluation,
                    ),
                    now=now,
                    anchor_message_id=anchor_message_id,
                )
                connection.execute("COMMIT")
            except sqlite3.IntegrityError as exc:
                _safe_rollback(connection)
                raise TeachingStateConflictError(
                    "教学状态写入冲突，请重试",
                    details={
                        "session_id": session_id,
                        "status": status,
                        "reason": str(exc),
                    },
                ) from exc
            except Exception:
                _safe_rollback(connection)
                raise

        return row

    # ------------------------------------------------------------ 错题分析工作流

    def now(self) -> str:
        """当前时间戳，与库里写入用的是同一套格式。

        单独开一个方法，是为了让服务层不必自己复制时间格式化逻辑——
        "库里那些时间戳长什么样"只应该有一个定义，就在这里。
        """
        return _now()

    def create_mistake_workflow(self, session_id: str) -> MistakeWorkflowRecord:
        """建一次错题分析，初始阶段是「等待上传图片」。"""
        workflow_id = new_id("mis")
        now = _now()
        with self.database.connect() as connection:
            with connection:
                connection.execute(
                    "INSERT INTO mistake_workflows "
                    "(id, session_id, stage, confirmed, created_at, updated_at) "
                    "VALUES (?, ?, ?, 0, ?, ?)",
                    (workflow_id, session_id, MISTAKE_STAGE_AWAITING_IMAGE, now, now),
                )
            row = connection.execute(
                _SELECT_MISTAKE_WORKFLOW, (workflow_id,)
            ).fetchone()

        if row is None:  # pragma: no cover - INSERT 之后必然存在
            raise StorageError(
                "错题分析写入后读取不到", details={"workflow_id": workflow_id}
            )
        return _to_mistake_workflow(row)

    def get_mistake_workflow(self, workflow_id: str) -> MistakeWorkflowRecord | None:
        with self.database.connect() as connection:
            row = connection.execute(
                _SELECT_MISTAKE_WORKFLOW, (workflow_id,)
            ).fetchone()
        return _to_mistake_workflow(row) if row else None

    def list_mistake_workflows(self, session_id: str) -> list[MistakeWorkflowRecord]:
        """该 Session 的全部错题分析，新的在前。"""
        with self.database.connect() as connection:
            rows = connection.execute(
                f"SELECT {_MISTAKE_WORKFLOW_COLUMNS} FROM mistake_workflows "
                "WHERE session_id = ? ORDER BY created_at DESC, id DESC",
                (session_id,),
            ).fetchall()
        return [_to_mistake_workflow(row) for row in rows]

    def write_mistake_workflow(
        self, workflow_id: str, payload: MistakeWorkflowWrite
    ) -> MistakeWorkflowRecord:
        """全量覆盖一行错题分析，返回写完之后的样子。

        **不做"先查再改"**：一条 UPDATE 本身就是原子的，读回来的一定是自己
        刚写进去的那一份，不存在读到中间态的可能。`rowcount == 0` 说明目标行
        不在了（Session 被清理时会级联删掉），转成结构化错误而不是静默成功。
        """
        now = _now()
        with self.database.connect() as connection:
            with connection:
                cursor = connection.execute(
                    "UPDATE mistake_workflows SET "
                    "stage = ?, image_name = ?, image_mime_type = ?, "
                    "image_byte_size = ?, image_width = ?, image_height = ?, "
                    "extraction_json = ?, selected_index = ?, confirmed = ?, "
                    "last_error = ?, updated_at = ? "
                    "WHERE id = ?",
                    (
                        payload.stage,
                        payload.image_name,
                        payload.image_mime_type,
                        payload.image_byte_size,
                        payload.image_width,
                        payload.image_height,
                        payload.extraction_json,
                        payload.selected_index,
                        int(payload.confirmed),
                        payload.last_error,
                        now,
                        workflow_id,
                    ),
                )
                if cursor.rowcount == 0:
                    raise StorageError(
                        "要更新的错题分析不存在，可能已经被清理",
                        details={"workflow_id": workflow_id},
                    )
            row = connection.execute(
                _SELECT_MISTAKE_WORKFLOW, (workflow_id,)
            ).fetchone()

        if row is None:  # pragma: no cover
            raise StorageError(
                "错题分析更新后读取不到", details={"workflow_id": workflow_id}
            )
        return _to_mistake_workflow(row)

    def abandon_unfinished_mistake_workflows(self, session_id: str) -> int:
        """把该 Session 上所有未完成的错题分析标成 `ABANDONED`，返回改动行数。

        "一个 Session 同时只有一次进行中的错题分析"由这里保证（`schema.py` 里
        说明了为什么不用部分唯一索引：跨多阶段的集合条件写不进 `WHERE`）。
        开新的分析前调一次即可；已经是终态的不会被碰。
        """
        now = _now()
        with self.database.connect() as connection:
            with connection:
                cursor = connection.execute(
                    "UPDATE mistake_workflows SET stage = ?, updated_at = ? "
                    "WHERE session_id = ? AND stage NOT IN (?, ?)",
                    (
                        MISTAKE_STAGE_ABANDONED,
                        now,
                        session_id,
                        MISTAKE_STAGE_SOLVED,
                        MISTAKE_STAGE_ABANDONED,
                    ),
                )
        return cursor.rowcount or 0

    # ------------------------------------------------------------ 家长配置项（V1.0）

    def get_app_setting(self, key: str) -> str | None:
        """读一个配置项；不存在返回 `None`（**不填默认值**，那是领域层的事）。"""
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT value FROM app_settings WHERE key = ?", (key,)
            ).fetchone()
        return None if row is None else row["value"]

    def list_app_settings(self) -> dict[str, str]:
        """全部配置项（键 → 值）。数量是个位数，整份读没有代价。"""
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT key, value FROM app_settings ORDER BY key"
            ).fetchall()
        return {row["key"]: row["value"] for row in rows}

    def put_app_setting(self, key: str, value: str) -> None:
        """写入一个配置项（存在即覆盖）。"""
        with self.database.connect() as connection:
            with connection:
                connection.execute(
                    "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                    "updated_at = excluded.updated_at",
                    (key, value, _now()),
                )

    def delete_app_setting(self, key: str) -> bool:
        """删掉一个配置项（回到"未设置"状态）。返回是否真的删了东西。"""
        with self.database.connect() as connection:
            with connection:
                cursor = connection.execute(
                    "DELETE FROM app_settings WHERE key = ?", (key,)
                )
        return cursor.rowcount > 0
