"""SQLite 连接与迁移执行。

设计要点
--------

1. **一次操作一条连接，用完即关**。SQLite 打开本地文件的成本是微秒级，
   用「短连接」换掉连接池与跨线程共享带来的复杂度；WAL 模式下并发读也不会
   互相阻塞。因此业务查询**没有**需要显式关闭的常驻连接——唯一的例外是
   下面的「守门连接」。

2. **守门连接（Windows + WAL 的已知坑）**：最后一个连接关闭时，SQLite 会把
   `-wal` / `-shm` 两个侧车文件**删掉**。之后若多个新连接同时打开、同时争抢
   重建这两个文件，在本机环境（杀毒软件 / 文件过滤驱动并发拦截下）会有输家
   被判定成只读（`attempt to write a readonly database`，实测可稳定复现）。
   所以 `Database` 惰性持有一条**不参与业务**的守门连接，让侧车文件常在——
   竞争窗口随之消失。它不执行任何业务 SQL，只在进程结束时随对象回收关闭。

3. **迁移幂等**。`ensure_ready()` 可以在 lifespan 和依赖注入里被重复调用，
   内部用一把锁 + 标志位保证只真正执行一次。

4. **数据库文件路径由 `Settings.database_file` 决定**（相对路径按 `backend/`
   解析），本模块不读取环境变量，也不做任何业务判断。

5. 线程安全说明：短连接 + WAL + `busy_timeout` 的组合允许 `asyncio.to_thread`
   把同步的 sqlite3 调用挪到线程池里执行，不会互相踩。
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.core.logging import get_logger
from app.db.errors import StorageError
from app.db.schema import MIGRATIONS, SCHEMA_VERSION, TABLES

logger = get_logger(__name__)

#: 拿不到写锁时的等待时间（秒）。本地单用户场景几乎不会触发。
BUSY_TIMEOUT_SECONDS = 5.0


def _read_user_version(connection: sqlite3.Connection) -> int:
    row = connection.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row else 0


def _is_duplicate_column(statement: str, error: sqlite3.Error) -> bool:
    """这条错误是不是"重复加列"——迁移重跑时唯一允许忽略的情况。

    两个条件都要满足：语句确实是 `ALTER TABLE`，且 SQLite 报的是重复列名。
    只看错误文本不看语句，会把别处的同名错误一起吞掉。
    """
    if not statement.lstrip().upper().startswith("ALTER TABLE"):
        return False
    return "duplicate column name" in str(error).lower()


class Database:
    """一个 SQLite 文件的连接工厂与迁移执行器。"""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path).expanduser()
        self._lock = threading.Lock()
        self._initialized = False
        # 守门连接：惰性建立，见模块文档第 2 点。它不属于任何业务操作。
        self._keeper: sqlite3.Connection | None = None
        self._keeper_lock = threading.Lock()

    @property
    def path(self) -> Path:
        """数据库文件的绝对（或配置原始）路径。"""
        return self._path

    # ------------------------------------------------------------ 守门连接

    def _ensure_keeper(self) -> None:
        """确保守门连接存在（只建一次；失败不影响业务路径）。"""
        if self._keeper is not None:
            return
        with self._keeper_lock:
            if self._keeper is not None:
                return
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                connection = sqlite3.connect(self._path, timeout=BUSY_TIMEOUT_SECONDS)
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA foreign_keys = ON")
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute("PRAGMA synchronous = NORMAL")
                # 摸一下库，确保 WAL 侧车文件此刻就被创建出来
                connection.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
            except (OSError, sqlite3.Error):  # pragma: no cover - 环境异常
                logger.exception("守门连接建立失败（并发打开仍可用，只是退回旧行为）")
                return
            self._keeper = connection

    def close(self) -> None:
        """关闭守门连接（测试与进程收尾用；不关也会随对象回收关闭）。"""
        with self._keeper_lock:
            if self._keeper is not None:
                try:
                    self._keeper.close()
                finally:
                    self._keeper = None

    # ------------------------------------------------------------ 连接

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """打开一条连接；退出时一定关闭。

        - 打开失败（目录不存在、文件被占用、无权限）统一抛 `StorageError`，
          异常信息里带上路径，便于排查；
        - 每条连接都会打开外键约束——SQLite 默认是关的，不开的话
          `ON DELETE CASCADE` 只是个装饰。
        """
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._ensure_keeper()
            connection = sqlite3.connect(self._path, timeout=BUSY_TIMEOUT_SECONDS)
        except (OSError, sqlite3.Error) as exc:
            raise StorageError(
                f"无法打开数据库 {self._path}",
                details={"path": str(self._path), "reason": type(exc).__name__},
            ) from exc

        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
            yield connection
        except sqlite3.Error as exc:
            raise StorageError(
                f"数据库操作失败：{exc}",
                details={"path": str(self._path), "reason": type(exc).__name__},
            ) from exc
        finally:
            connection.close()

    # ------------------------------------------------------------ 迁移

    def ensure_ready(self) -> None:
        """建立/升级表结构。幂等，可重复调用。"""
        if self._initialized:
            return
        with self._lock:
            if self._initialized:  # 双重检查：并发请求下只做一次
                return
            self._migrate()
            self._initialized = True

    def _migrate(self) -> None:
        with self.connect() as connection:
            current = _read_user_version(connection)
            if current > SCHEMA_VERSION:
                raise StorageError(
                    f"数据库版本 v{current} 高于本程序支持的 v{SCHEMA_VERSION}，"
                    "请升级程序，或改用备份的数据库文件",
                    details={"path": str(self._path), "user_version": current},
                )

            applied: list[int] = []
            for version, statements in MIGRATIONS:
                if version <= current:
                    continue
                if not isinstance(version, int):  # pragma: no cover - 防御性
                    raise StorageError("迁移版本号必须是整数")
                for statement in statements:
                    try:
                        connection.execute(statement)
                    except sqlite3.OperationalError as exc:
                        # `ALTER TABLE ... ADD COLUMN` 没有 `IF NOT EXISTS`，
                        # 而迁移体是"逐条执行、最后才改 user_version"的：如果在
                        # 加完列、还没记版本号时进程被强杀，下次启动就会重跑整段，
                        # 此时该列已存在，SQLite 报 "duplicate column name"。
                        #
                        # 只有**这一种**情况允许忽略（且必须确实是 ALTER 语句），
                        # 其余错误照常抛出——迁移失败不能静默。
                        if _is_duplicate_column(statement, exc):
                            logger.debug("迁移重复添加列，已忽略：%s", statement)
                            continue
                        raise
                # PRAGMA 不接受参数占位符，只能内联；version 来自本模块常量，
                # 且上面已校验为 int，不存在注入面。
                connection.execute(f"PRAGMA user_version = {version:d}")
                applied.append(version)

        if applied:
            logger.info(
                "数据库迁移完成：%s → schema v%d（本次应用 %s）",
                self._path,
                SCHEMA_VERSION,
                applied,
            )
        else:
            logger.debug("数据库已是最新：%s（schema v%d）", self._path, current)

    # ------------------------------------------------------------ 自检

    def schema_version(self) -> int:
        """读取数据库里实际记录的版本号（不触发迁移）。"""
        with self.connect() as connection:
            return _read_user_version(connection)

    def table_names(self) -> list[str]:
        """列出数据库里已存在的业务表，按 schema 定义顺序返回。"""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        existing = {row[0] for row in rows}
        return [name for name in TABLES if name in existing]

    def describe(self) -> dict[str, object]:
        """给 `python -m app.db` 与现场排查用的概要信息。"""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
            existing = {row[0] for row in rows}
            counts: dict[str, int] = {}
            for name in TABLES:
                if name not in existing:
                    continue
                # 表名来自 schema.TABLES 常量，不是外部输入
                row = connection.execute(f"SELECT COUNT(*) FROM {name}").fetchone()
                counts[name] = int(row[0]) if row else 0
            version = _read_user_version(connection)

        return {
            "path": str(self._path),
            "exists": self._path.is_file(),
            "schema_version": version,
            "expected_schema_version": SCHEMA_VERSION,
            "tables": counts,
        }
