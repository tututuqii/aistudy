"""SQLite 表结构定义与迁移清单。

这是仓库里**唯一**写 DDL 的地方：路由层、服务层、测试都不得内嵌 `CREATE TABLE`
（`00_GLOBAL.md`：建立 SQLite 初始化和访问层，不让 SQL 散落在 API 路由中）。

迁移策略
--------
用 SQLite 自带的 `PRAGMA user_version` 记录「已应用到第几号迁移」，不额外建版本表。

- `MIGRATIONS` 只允许**追加**，不允许修改或删除历史项——老数据库靠它原地升级；
- 每个迁移里的语句都必须幂等（`IF NOT EXISTS`），这样即使上次升级写到一半
  被强杀，下次启动重跑也是安全的；
- 升级路径 = 从 `user_version + 1` 起依次执行到 `SCHEMA_VERSION`。

新增一个迁移的做法
------------------
1. 追加一组 `(版本号, (语句…))` 到 `MIGRATIONS` 末尾，版本号必须是连续的整数；
2. 把 `SCHEMA_VERSION` 改成新版本号；
3. 如果新建了表，把它加进 `TABLES`。

只要遵守这三步，`python -m app.db` 就会自动把老库升到新版本，无需手工 SQL。
"""

from __future__ import annotations

#: 当前期望的表结构版本，等于 MIGRATIONS 里最大的版本号
SCHEMA_VERSION = 1

#: 学生身份（V0.4 为「设备本地匿名标识」，不是登录账号）
_TABLE_STUDENTS = """
CREATE TABLE IF NOT EXISTS students (
    id           TEXT PRIMARY KEY,
    display_name TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL
)
"""

#: 学习 Session：一段有明确开始与结束的学习过程
_TABLE_SESSIONS = """
CREATE TABLE IF NOT EXISTS sessions (
    id         TEXT PRIMARY KEY,
    student_id TEXT NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    subject    TEXT NOT NULL,
    title      TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'active'
               CHECK (status IN ('active', 'finished')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    ended_at   TEXT
)
"""

#: 聊天消息。
#: 注意：`provider` 只用于 assistant 消息；**没有任何承载思考内容的列**，
#: `00_GLOBAL.md` 要求 reasoning 不得写入消息历史。
_TABLE_MESSAGES = """
CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role       TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content    TEXT NOT NULL,
    provider   TEXT,
    created_at TEXT NOT NULL
)
"""

_INDEX_SESSIONS_BY_STUDENT = """
CREATE INDEX IF NOT EXISTS idx_sessions_student
    ON sessions (student_id, status)
"""

_INDEX_MESSAGES_BY_SESSION = """
CREATE INDEX IF NOT EXISTS idx_messages_session
    ON messages (session_id, id)
"""

#: 迁移清单：(目标版本号, 该版本的语句)。版本号必须从 1 开始连续递增。
MIGRATIONS: tuple[tuple[int, tuple[str, ...]], ...] = (
    (
        1,
        (
            _TABLE_STUDENTS,
            _TABLE_SESSIONS,
            _TABLE_MESSAGES,
            _INDEX_SESSIONS_BY_STUDENT,
            _INDEX_MESSAGES_BY_SESSION,
        ),
    ),
)

#: 全部业务表，供自检、迁移诊断与测试使用
TABLES: tuple[str, ...] = ("students", "sessions", "messages")

#: Session 状态取值
SESSION_ACTIVE = "active"
SESSION_FINISHED = "finished"
SESSION_STATUSES: tuple[str, ...] = (SESSION_ACTIVE, SESSION_FINISHED)

#: 消息角色取值
ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"
MESSAGE_ROLES: tuple[str, ...] = (ROLE_USER, ROLE_ASSISTANT)

#: 前端「开始学习」可选的科目。
#: 故意不加进数据库 CHECK 约束：以后新增科目只改这里即可，不需要迁移老库。
SESSION_SUBJECTS: tuple[str, ...] = ("math", "chinese", "english", "other")

#: 科目 → 中文名。服务端统一给出中文名，避免前端各写一份。
SUBJECT_LABELS: dict[str, str] = {
    "math": "数学",
    "chinese": "语文",
    "english": "英语",
    "other": "其他",
}
