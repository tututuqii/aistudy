"""SQLite 初始化、迁移与连接配置的自动测试。

不依赖真实模型或网络：全部在 `tmp_path` 下的临时数据库上完成。
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

from app.core.config import BACKEND_ROOT, Settings
from app.db.database import Database
from app.db.errors import StorageError
from app.db.schema import (
    MIGRATIONS,
    SCHEMA_VERSION,
    SESSION_SUBJECTS,
    TABLES,
    TEACHING_STATE_ABANDONED,
    TEACHING_STATE_ACTIVE,
    TEACHING_STATE_IDLE,
    TEACHING_STATE_SOLVED,
    TEACHING_STATE_STATUSES,
)


@pytest.fixture()
def database(tmp_path: Path) -> Database:
    return Database(tmp_path / "sub" / "app.db")


# ------------------------------------------------------------- 建表与迁移


def test_ensure_ready_creates_every_business_table(database: Database) -> None:
    database.ensure_ready()

    assert database.table_names() == list(TABLES)


def test_ensure_ready_creates_missing_parent_directories(database: Database) -> None:
    assert not database.path.parent.exists()

    database.ensure_ready()

    assert database.path.is_file()


def test_schema_version_is_recorded(database: Database) -> None:
    database.ensure_ready()

    assert database.schema_version() == SCHEMA_VERSION


def test_ensure_ready_is_idempotent(database: Database) -> None:
    database.ensure_ready()
    database.ensure_ready()
    database.ensure_ready()

    assert database.schema_version() == SCHEMA_VERSION
    assert database.table_names() == list(TABLES)


def test_existing_data_survives_a_second_ensure_ready(database: Database) -> None:
    database.ensure_ready()
    with database.connect() as connection:
        with connection:
            connection.execute(
                "INSERT INTO students (id, display_name, created_at) VALUES (?, ?, ?)",
                ("stu-1", "", "2026-01-01T00:00:00.000+00:00"),
            )

    database.ensure_ready()

    with database.connect() as connection:
        row = connection.execute("SELECT COUNT(*) FROM students").fetchone()
    assert int(row[0]) == 1


def test_migration_versions_are_contiguous_from_one() -> None:
    """迁移链必须从 1 开始连续，否则老库会永远升不上来。"""
    versions = [version for version, _ in MIGRATIONS]

    assert versions == list(range(1, len(MIGRATIONS) + 1))
    assert versions[-1] == SCHEMA_VERSION


def test_database_newer_than_the_program_is_rejected(database: Database) -> None:
    """用新版本程序建的库，不能被老程序悄悄降级使用。"""
    database.ensure_ready()
    future = SCHEMA_VERSION + 5
    with database.connect() as connection:
        connection.execute(f"PRAGMA user_version = {future}")

    fresh = Database(database.path)
    with pytest.raises(StorageError) as excinfo:
        fresh.ensure_ready()

    assert "高于本程序支持" in excinfo.value.message
    assert excinfo.value.code == "storage_error"


# ------------------------------------------------------------- 连接配置


def test_foreign_keys_are_enforced_on_every_connection(database: Database) -> None:
    """SQLite 默认不开外键，本层必须自己打开，否则级联删除只是装饰。"""
    database.ensure_ready()

    with database.connect() as connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO messages "
                "(session_id, role, content, provider, created_at) "
                "VALUES (?, ?, ?, NULL, ?)",
                ("no-such-session", "user", "你好", "2026-01-01T00:00:00.000+00:00"),
            )


def test_journal_mode_is_wal(database: Database) -> None:
    """WAL 让「短连接 + 并发读」成立，也是本层敢用线程池的前提。"""
    with database.connect() as connection:
        mode = connection.execute("PRAGMA journal_mode").fetchone()[0]

    assert str(mode).lower() == "wal"


def test_connection_is_closed_after_the_context_exits(database: Database) -> None:
    with database.connect() as connection:
        pass

    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


def test_open_failure_is_a_structured_storage_error(tmp_path: Path) -> None:
    """把一个目录当成数据库文件打开，必须给出结构化错误而不是裸异常。"""
    directory = tmp_path / "a-directory"
    directory.mkdir()

    with pytest.raises(StorageError) as excinfo:
        Database(directory).ensure_ready()

    assert excinfo.value.code == "storage_error"
    assert str(directory) in str(excinfo.value.details["path"])


# ------------------------------------------------------------- 自检信息


def test_describe_reports_counts_and_version(database: Database) -> None:
    database.ensure_ready()

    info = database.describe()

    assert info["schema_version"] == SCHEMA_VERSION
    assert info["expected_schema_version"] == SCHEMA_VERSION
    assert info["exists"] is True
    assert set(info["tables"]) == set(TABLES)  # type: ignore[arg-type]
    assert all(count == 0 for count in info["tables"].values())  # type: ignore[union-attr]


# ------------------------------------------------------------- 初始化命令


def test_cli_initializes_the_database(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    from app.db.__main__ import main

    target = tmp_path / "cli.db"

    assert main(["--path", str(target)]) == 0

    output = capsys.readouterr().out
    assert "结构版本" in output
    assert str(target) in output
    for table in TABLES:
        assert table in output
    assert Database(target).table_names() == list(TABLES)


def test_cli_quiet_mode_prints_only_the_path(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    from app.db.__main__ import main

    target = tmp_path / "quiet.db"

    assert main(["--path", str(target), "--quiet"]) == 0

    assert capsys.readouterr().out.strip() == str(target)


def test_cli_failure_returns_nonzero(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """把目录当数据库文件 → CLI 必须报错退出，而不是抛出裸异常。"""
    from app.db.__main__ import main

    directory = tmp_path / "not-a-db"
    directory.mkdir()

    assert main(["--path", str(directory), "--quiet"]) == 1
    assert "失败" in capsys.readouterr().err


# ------------------------------------------------------------- 配置解析


def test_relative_database_path_resolves_under_backend_root() -> None:
    """相对路径按 backend/ 解析，这样从仓库根或 backend/ 启动都指向同一个库。"""
    settings = Settings(_env_file=None, database_path="data/app.db")  # type: ignore[call-arg]

    assert settings.database_file == (BACKEND_ROOT / "data" / "app.db")


def test_absolute_database_path_is_used_as_is(tmp_path: Path) -> None:
    target = tmp_path / "absolute.db"
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None, database_path=str(target)
    )

    assert settings.database_file == target


def test_expected_tables_and_subjects_are_declared() -> None:
    """守住 schema 里的公开常量，避免被无意改掉。"""
    # V0.6.7 新增错题分析工作流表（v4）；V0.9 新增学习画像三张表（v5）：
    # knowledge_points（受控知识点词表）/ learning_events（事件流水）/ mistakes（错题长期记录）；
    # V1.0 新增 app_settings（家长配置项与家长密码哈希，v6）。
    assert TABLES == (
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
    assert SESSION_SUBJECTS == ("math", "chinese", "english", "other")
    assert TEACHING_STATE_STATUSES == (
        TEACHING_STATE_IDLE,
        TEACHING_STATE_ACTIVE,
        TEACHING_STATE_SOLVED,
        TEACHING_STATE_ABANDONED,
    )


def test_module_is_runnable_with_python_m(tmp_path: Path) -> None:
    """`python -m app.db` 必须真的能跑（防止 __main__ 导入期就炸）。"""
    import subprocess

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.db",
            "--path",
            str(tmp_path / "subprocess.db"),
            "--quiet",
        ],
        cwd=str(BACKEND_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "subprocess.db").is_file()
