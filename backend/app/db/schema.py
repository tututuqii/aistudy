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
#: v2 = V0.6.3 引入 `teaching_states`；v3 = V0.6.6 给 `messages` 加教学元数据列；
#: v4 = V0.6.7 引入 `mistake_workflows`（图片错题分析）；v5 = V0.9 引入画像三张表；
#: v6 = V1.0 引入 `app_settings`（家长配置项 + 家长密码哈希）
SCHEMA_VERSION = 6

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
#:
#: 教学元数据（`question_type` / `teaching_strategy` / `hint_level` /
#: `allow_final_answer`）由**迁移 v3** 追加，不写在这条历史迁移语句里
#: （历史迁移项不许改动：`MIGRATIONS` 只允许追加）。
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

#: 教学状态（V0.6.3）：一段学习里「当前这道题教到哪了」。
#:
#: 这张表是**状态流水**：每次状态迁移插一行，当前状态 = 该 Session 最新的一行
#: （`ORDER BY id DESC LIMIT 1`）。这样 reset 的 `ACTIVE → ABANDONED → IDLE`
#: 在库里是真实可查的两行，而不是一个被覆盖掉的字段。
#:
#: `hint_level` 存的是等级号（0～6），`strategy` 存枚举**成员名**——
#: 与 `TeachingDecision.to_dict()` 同一套写法，避免"库里一套、接口另一套"。
_TABLE_TEACHING_STATES = """
CREATE TABLE IF NOT EXISTS teaching_states (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id        TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    status            TEXT NOT NULL
                      CHECK (status IN ('IDLE', 'ACTIVE', 'SOLVED', 'ABANDONED')),
    strategy          TEXT,
    anchor_message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
    hint_level        INTEGER
                      CHECK (hint_level IS NULL OR (hint_level BETWEEN 0 AND 6)),
    failed_attempts   INTEGER NOT NULL DEFAULT 0 CHECK (failed_attempts >= 0),
    stuck_count       INTEGER NOT NULL DEFAULT 0 CHECK (stuck_count >= 0),
    last_evaluation   TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
)
"""

#: 「一名 Session 同时最多有一个活动教学状态」——由**部分唯一索引**在数据库层
#: 保证。不能只靠调用方自觉：并发下"先查后插"必然会漏，而漏了就会同时存在
#: 两个活动状态，之后的 Hint 升级会作用在错的那一个上。
_INDEX_TEACHING_STATES_ACTIVE = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_teaching_states_active
    ON teaching_states (session_id) WHERE status = 'ACTIVE'
"""

#: 「取这个 Session 的最新状态」是教学链路里最高频的一次查询，给它一个索引。
_INDEX_TEACHING_STATES_BY_SESSION = """
CREATE INDEX IF NOT EXISTS idx_teaching_states_session
    ON teaching_states (session_id, id DESC)
"""

#: 消息上的教学元数据（V0.6.6）。
#:
#: 四列都是**可空**的：V0.6.6 之前的消息没有元数据，读回来必须是"没有这一项"，
#: 而不是被填成某个默认值——否则分不清"这轮是按 DIRECT 答的"和"这轮压根没走过教学链路"。
#:
#: 值域刻意**不加 CHECK**：`question_type` 归分类器词表、`teaching_strategy` /
#: `hint_level` 归教学词表，数据层不认识它们（依赖方向恒为 `上层 → db`），
#: 加了 CHECK 就等于把两张词表复制进 DDL。这与 `teaching_states.last_evaluation`
#: 的取舍一致——约束由构造入口保证，不由数据库保证。
#:
#: `allow_final_answer` 存 0/1（SQLite 没有布尔类型），读回来还原成 `bool | None`。
#:
#: 为什么要拆成四条 `ALTER TABLE`：SQLite 的 `ADD COLUMN` 一次只能加一列，
#: 而且**没有** `IF NOT EXISTS`。幂等性由 `app.db.database` 的迁移执行器兜住
#: （"重复加列"这一种错误被忽略，见那里的说明）。
_MESSAGES_ADD_METADATA: tuple[str, ...] = (
    "ALTER TABLE messages ADD COLUMN question_type TEXT",
    "ALTER TABLE messages ADD COLUMN teaching_strategy TEXT",
    "ALTER TABLE messages ADD COLUMN hint_level INTEGER",
    "ALTER TABLE messages ADD COLUMN allow_final_answer INTEGER",
)

#: 教学状态取值（V0.6.3）。
#:
#: 这里的字符串与 DDL 里的 CHECK、以及 `app.teaching.taxonomy.TeachingStateStatus`
#: 是同一套取值（有一条测试往库里真插一行非法状态，确认约束在起作用）。
#: 数据层故意用**普通字符串**而不是导入教学包的枚举：依赖方向只能是
#: `teaching -> db`，反过来会让「换掉教学引擎」变成一次全库改动。
TEACHING_STATE_IDLE = "IDLE"
TEACHING_STATE_ACTIVE = "ACTIVE"
TEACHING_STATE_SOLVED = "SOLVED"
TEACHING_STATE_ABANDONED = "ABANDONED"
TEACHING_STATE_STATUSES: tuple[str, ...] = (
    TEACHING_STATE_IDLE,
    TEACHING_STATE_ACTIVE,
    TEACHING_STATE_SOLVED,
    TEACHING_STATE_ABANDONED,
)

#: 错题分析工作流（V0.6.7）：一次"上传图片 → 识别 → 确认 → 引导订正"的进度。
#:
#: 为什么单独一张表而不是挂在 `teaching_states` 上：这是**两件事**。
#: `teaching_states` 回答"这道题教到哪个提示等级了"，`mistake_workflows` 回答
#: "这次图片分析走到哪一步了"。硬合进一张表会让"等待上传图片"变成一种教学状态，
#: 而它显然不是。进入引导之后，教学环节仍然走 `teaching_states`
#: （策略为 `MISTAKE_ANALYSIS`），所以并没有第二套状态机。
#:
#: 图片本体**不入库**：只存服务端生成的文件名与元信息，文件躺在
#: `app.vision.ImageStore` 的临时目录里，确认进入引导后即被删除。
#: 库里留下 `extraction_json`（识别结果）——那是引导时要用的内容，
#: 而且不含原始像素，隐私面小得多。
_TABLE_MISTAKE_WORKFLOWS = """
CREATE TABLE IF NOT EXISTS mistake_workflows (
    id              TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    stage           TEXT NOT NULL
                    CHECK (stage IN ('AWAITING_IMAGE', 'EXTRACTING',
                                     'AWAITING_CONFIRMATION', 'ANALYZING',
                                     'GUIDING', 'SOLVED', 'ABANDONED')),
    image_name      TEXT,
    image_mime_type TEXT,
    image_byte_size INTEGER,
    image_width     INTEGER,
    image_height    INTEGER,
    extraction_json TEXT,
    selected_index  INTEGER,
    confirmed       INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
)
"""

#: 「一个 Session 同时只有一次进行中的错题分析」不靠唯一索引强制：
#: 与教学状态不同，"进行中"横跨好几个阶段，部分唯一索引的 WHERE 写不下这种集合
#: 条件。改由 `MistakeWorkflowService.start()` 显式把未完成的置为 `ABANDONED`
#: （同进程内的串行操作，够用且更好解释）。
#: 这个索引服务的是最常用的查询：按 Session 找它的错题分析。
_INDEX_MISTAKE_WORKFLOWS_BY_SESSION = """
CREATE INDEX IF NOT EXISTS idx_mistake_workflows_session
    ON mistake_workflows (session_id, stage)
"""

#: 错题分析的阶段取值（V0.6.7）。
#:
#: 与 `app.mistake.states.MistakeStage` 是同一套取值（有一条测试往库里真插一行
#: 非法阶段，确认 CHECK 在起作用）。数据层用普通字符串而不是导入领域枚举：
#: 依赖方向恒为 `mistake -> db`，反过来会让"换掉错题流程"变成一次全库改动。
MISTAKE_STAGE_AWAITING_IMAGE = "AWAITING_IMAGE"
MISTAKE_STAGE_EXTRACTING = "EXTRACTING"
MISTAKE_STAGE_AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
MISTAKE_STAGE_ANALYZING = "ANALYZING"
MISTAKE_STAGE_GUIDING = "GUIDING"
MISTAKE_STAGE_SOLVED = "SOLVED"
MISTAKE_STAGE_ABANDONED = "ABANDONED"
MISTAKE_STAGES: tuple[str, ...] = (
    MISTAKE_STAGE_AWAITING_IMAGE,
    MISTAKE_STAGE_EXTRACTING,
    MISTAKE_STAGE_AWAITING_CONFIRMATION,
    MISTAKE_STAGE_ANALYZING,
    MISTAKE_STAGE_GUIDING,
    MISTAKE_STAGE_SOLVED,
    MISTAKE_STAGE_ABANDONED,
)

#: 已经结束、不会再推进的阶段。数据层用它判断"还有没有未完成的分析"。
TERMINAL_MISTAKE_STAGES: tuple[str, ...] = (
    MISTAKE_STAGE_SOLVED,
    MISTAKE_STAGE_ABANDONED,
)

#: 学习事件流水（V0.9）：画像的**唯一事实来源**。
#:
#: 为什么是一张流水表而不是几张统计表：统计口径会变（今天要"提示分布"，
#: 明天可能要"按周看"），而事件是事实。所有 Dashboard 数字都由这张表
#: **确定性聚合**出来，不让 LLM 参与，也不预存派生结果。
#:
#: 幂等靠 `dedup_key` 唯一约束 + `INSERT OR IGNORE`：一问一答只可能记一次
#: （键里带助手消息 id / 工作流 id），所以重复的 SSE done、重放请求、
#: 失败重试都不会把同一个学习行为记两遍。删除 Session 也不会导致重复统计——
#: 事件随会话级联删除，重放同样的回合会因为消息 id 已经是新的而记成新事件，
#: 不存在"把旧事件再算一次"的路径。
#:
#: `hint_level` / `success` 允许为空：不是每个学习行为都有提示等级或对错
#: （比如一次普通提问）。聚合时缺失值走**明确的"未标注"桶**，不静默丢掉。
_TABLE_LEARNING_EVENTS = """
CREATE TABLE IF NOT EXISTS learning_events (
    id              TEXT PRIMARY KEY,
    student_id      TEXT NOT NULL,
    session_id      TEXT REFERENCES sessions(id) ON DELETE CASCADE,
    subject         TEXT,
    knowledge_point TEXT,
    event_type      TEXT NOT NULL,
    hint_level      INTEGER,
    success         INTEGER,
    duration_ms     INTEGER NOT NULL DEFAULT 0,
    dedup_key       TEXT NOT NULL,
    created_at      TEXT NOT NULL
)
"""

#: 事件表的核心索引：按学生 + 时间取数（Dashboard 的所有查询都是这个形状）。
_INDEX_LEARNING_EVENTS_BY_STUDENT = """
CREATE INDEX IF NOT EXISTS idx_learning_events_student
    ON learning_events (student_id, created_at)
"""

#: 幂等键唯一索引：并发/重放写入时第二个 INSERT 会被 OR IGNORE 丢掉。
_INDEX_LEARNING_EVENTS_DEDUP = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_learning_events_dedup
    ON learning_events (dedup_key)
"""

#: 受控知识点词表（V0.9）：粒度 = 科目 × 题型。
#:
#: 为什么是这个粒度：在"不让 LLM 编造"的前提下，唯一确定性的知识点信号就是
#: 分类器的（科目, 题型）。更细的知识点（"一元一次方程"）需要模型判断，
#: 属于后续版本；这里先给出**诚实且可用**的粒度，并在 Dashboard 上写清楚。
_TABLE_KNOWLEDGE_POINTS = """
CREATE TABLE IF NOT EXISTS knowledge_points (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    subject    TEXT,
    created_at TEXT NOT NULL
)
"""

_INDEX_KNOWLEDGE_POINTS_BY_SUBJECT = """
CREATE INDEX IF NOT EXISTS idx_knowledge_points_subject
    ON knowledge_points (subject, name)
"""

#: 错题长期记录（V0.9）：一次错题分析在**订正阶段**留下的画像。
#:
#: 只存文字与判定，**不存图片**（spec 明确：不得直接保存不必要的原始图片作为
#: 长期画像）。一次工作流最多一行（`workflow_id` 唯一）；订正结果在 solution
#: 阶段回填，回填是 `WHERE final_correct IS NULL` 的幂等更新。
_TABLE_MISTAKES = """
CREATE TABLE IF NOT EXISTS mistakes (
    id              TEXT PRIMARY KEY,
    workflow_id     TEXT NOT NULL,
    student_id      TEXT NOT NULL,
    session_id      TEXT,
    subject         TEXT,
    knowledge_point TEXT,
    error_type      TEXT,
    question_text   TEXT,
    hint_level      INTEGER,
    final_correct   INTEGER,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
)
"""

_INDEX_MISTAKES_BY_STUDENT = """
CREATE INDEX IF NOT EXISTS idx_mistakes_student
    ON mistakes (student_id, knowledge_point, error_type)
"""

#: 一次工作流一行：重复确认不会写第二行（配合 INSERT OR IGNORE）。
_INDEX_MISTAKES_BY_WORKFLOW = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_mistakes_workflow
    ON mistakes (workflow_id)
"""

#: 家长配置项与后台凭据（V1.0）：一台设备一份的**键值**表。
#:
#: 为什么不加列到 `students`：这台设备的"学生是谁、几年级"与"云端开没开、
#: 教学多严格"是**应用级**配置，不是某个匿名设备标识的属性——家长可能从
#: 自己手机打开后台，那时 `X-Student-Id` 与学生学习用的根本不是同一个值。
#: 存成一行 KV，读写都只认键，避免出现"配置跟着哪台设备走"这种说不清的状态。
#:
#: 为什么不建一张强类型的单行表：这一版只有 6 个键，且取值集合会随版本增加；
#: KV + 领域层校验（`app/admin/taxonomy.py` 是唯一词表）比每次加一项就迁移一次
#: 表结构更稳。**校验不在这里做**：数据层不认识配置项的取值。
#:
#: `admin_password_hash` 也走这张表，值是 scrypt 自描述串（含盐与参数）。
#: **明文密码任何情况下都不落库、不落日志。**
_TABLE_APP_SETTINGS = """
CREATE TABLE IF NOT EXISTS app_settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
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
    (
        2,
        (
            _TABLE_TEACHING_STATES,
            _INDEX_TEACHING_STATES_ACTIVE,
            _INDEX_TEACHING_STATES_BY_SESSION,
        ),
    ),
    (
        3,
        _MESSAGES_ADD_METADATA,
    ),
    (
        4,
        (
            _TABLE_MISTAKE_WORKFLOWS,
            _INDEX_MISTAKE_WORKFLOWS_BY_SESSION,
        ),
    ),
    (
        5,
        (
            _TABLE_LEARNING_EVENTS,
            _INDEX_LEARNING_EVENTS_BY_STUDENT,
            _INDEX_LEARNING_EVENTS_DEDUP,
            _TABLE_KNOWLEDGE_POINTS,
            _INDEX_KNOWLEDGE_POINTS_BY_SUBJECT,
            _TABLE_MISTAKES,
            _INDEX_MISTAKES_BY_STUDENT,
            _INDEX_MISTAKES_BY_WORKFLOW,
        ),
    ),
    (
        6,
        (_TABLE_APP_SETTINGS,),
    ),
)

#: 全部业务表，供自检、迁移诊断与测试使用
TABLES: tuple[str, ...] = (
    "students",
    "sessions",
    "messages",
    "teaching_states",
    "mistake_workflows",
    "knowledge_points",
    "learning_events",
    "mistakes",
    "app_settings",
)

#: 学习事件类型取值（V0.9）。
#:
#: 与 `app.profile.taxonomy.LearningEventType` 是同一套取值（有一条测试往库里
#: 真插一行非法类型，确认 CHECK 不在库里、由领域层把关——数据层用普通字符串，
#: 依赖方向恒为 `profile -> db`）。
EVENT_TYPE_QUESTION = "question"
EVENT_TYPE_ANSWER_ATTEMPT = "answer_attempt"
EVENT_TYPE_MISTAKE_CONFIRMED = "mistake_confirmed"
EVENT_TYPE_MISTAKE_CORRECTED = "mistake_corrected"
EVENT_TYPE_MISTAKE_ABANDONED = "mistake_abandoned"
LEARNING_EVENT_TYPES: tuple[str, ...] = (
    EVENT_TYPE_QUESTION,
    EVENT_TYPE_ANSWER_ATTEMPT,
    EVENT_TYPE_MISTAKE_CONFIRMED,
    EVENT_TYPE_MISTAKE_CORRECTED,
    EVENT_TYPE_MISTAKE_ABANDONED,
)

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
