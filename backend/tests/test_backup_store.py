"""备份与恢复（V1.0）：可验证、可恢复，而且**只删自己放进去的东西**。

清理逻辑会删文件，所以这里的重点不是"能删"，而是"删不到别的"：

- 数据库本体、错题图片、别人放进备份目录的文件，一律不动；
- 带路径的文件名（`../../app.db`）在解析阶段就被拒绝；
- 校验不过的备份**当场作废**，不留"存在但其实不能用"的文件；
- 恢复前先抢写锁 + 先做安全副本，失败点都在覆盖之前。
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

import pytest

from app.backup.errors import BackupError, BackupNotFoundError, InvalidBackupNameError
from app.backup.store import BACKUP_NAME_PATTERN, BackupStore
from app.db.repository import Repository
from app.db.schema import SCHEMA_VERSION

RETENTION_DAYS = 14


@pytest.fixture()
def store(tmp_path: Path) -> BackupStore:
    return BackupStore(
        backup_dir=tmp_path / "backups", source_db=tmp_path / "app.db", retention_days=RETENTION_DAYS
    )


def seeded_repository(store: BackupStore) -> Repository:
    """建库并写一段真实历史（会话 + 消息 + 教学状态），返回仓库。"""
    repository = Repository(store.source_db)
    repository.ensure_ready()
    session = repository.create_session(student_id="stu-backup", subject="math")
    repository.append_turn(
        session_id=session.id,
        user_content="3x+5=20 怎么做",
        assistant_content="先把常数项移到另一边。",
        provider="local",
    )
    repository.append_turn(
        session_id=session.id,
        user_content="然后呢",
        assistant_content="两边同时除以 3。",
        provider="local",
    )
    return repository


def touch_old(path: Path, days: float) -> None:
    stamp = time.time() - days * 86400
    os.utime(path, (stamp, stamp))


# ---------------------------------------------------------------- 创建与校验


def test_create_writes_a_verified_backup_and_a_manifest(store: BackupStore, tmp_path: Path) -> None:
    seeded_repository(store)

    created = store.create()

    assert created.name.startswith("app-")
    assert BACKUP_NAME_PATTERN.match(created.name)
    assert created.path.is_file()
    assert created.verified is True
    manifest = tmp_path / "backups" / created.name.replace(".db", ".json")
    assert manifest.is_file()
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert payload["integrity"] == "ok"
    assert payload["schema_version"] == SCHEMA_VERSION
    # 两问两答 = 4 行：一个回合在 messages 里是两行
    assert payload["row_counts"]["messages"] == 4
    assert payload["row_counts"]["sessions"] == 1


def test_backup_captures_data_that_is_still_in_the_wal(store: BackupStore) -> None:
    """在线备份必须是"含最近一次提交"的快照。

    WAL 模式下刚提交的内容可能还躺在 `-wal` 里没有并入主文件；
    直接复制文件会得到一个落后的库——这条测的就是没有落后。
    """
    repository = seeded_repository(store)
    repository.append_turn(
        session_id=repository.list_sessions_for_student(student_id="stu-backup")[0].id,
        user_content="最后一问",
        assistant_content="最后一答",
        provider="local",
    )

    created = store.create()

    assert created.report is not None
    assert created.report.row_counts["messages"] == 6


def test_create_refuses_when_there_is_no_database(store: BackupStore) -> None:
    """还没有库就备份：报错，而不是产出一个 0 行的"看起来成功"的文件。"""
    with pytest.raises(BackupError) as caught:
        store.create()

    assert "还没有数据库" in caught.value.message
    assert not list(store.root.glob("*.db"))


def test_two_backups_in_the_same_second_do_not_overwrite_each_other(store: BackupStore) -> None:
    seeded_repository(store)

    first = store.create()
    second = store.create()

    assert first.name != second.name
    assert BACKUP_NAME_PATTERN.match(second.name), "同秒的下一份也必须在命名规范之内"
    assert len(store.list()) == 2


def test_corrupted_backup_is_never_left_behind(store: BackupStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验不过就当场删掉：留一个"存在但是废的"备份比没有备份更危险。"""
    seeded_repository(store)
    original = BackupStore._inspect

    def fake_inspect(self, path: Path):  # noqa: ANN001
        from app.backup.store import VerificationReport

        return VerificationReport(False, "database disk image is malformed", 0, {}, ("坏了",))

    monkeypatch.setattr(BackupStore, "_inspect", fake_inspect)
    with pytest.raises(BackupError):
        store.create()
    monkeypatch.setattr(BackupStore, "_inspect", original)

    assert store.list() == []
    assert not any(store.root.glob("app-*.db"))


def test_verify_reports_on_an_existing_file(store: BackupStore) -> None:
    seeded_repository(store)
    created = store.create()

    report = store.verify(created.name)

    assert report.ok is True
    assert report.row_counts["sessions"] == 1


# ---------------------------------------------------------------- 删除边界


def test_purge_only_touches_named_files_in_the_backup_dir(store: BackupStore, tmp_path: Path) -> None:
    seeded_repository(store)
    old = store.create()
    touch_old(old.path, days=RETENTION_DAYS + 1)
    recent = store.create()

    # 目录里还有三样"不是备份"的东西：数据库本体、图片、家长自己放的文件
    outside = tmp_path / "app.db.backup"
    outside.write_bytes(b"do not touch")
    (store.root / "notes.txt").write_text("家长自己的文件", encoding="utf-8")
    ImageDir = tmp_path / "mistake_images"
    ImageDir.mkdir(exist_ok=True)
    (ImageDir / "keep.png").write_bytes(b"\x89PNG")

    removed = store.purge_expired()

    assert removed == [old.name]
    assert store.source_db.is_file(), "数据库本体绝不能被备份清理删掉"
    assert outside.is_file()
    assert (store.root / "notes.txt").is_file()
    assert (ImageDir / "keep.png").is_file()
    assert [item.name for item in store.list()] == [recent.name]


def test_purge_removes_the_manifest_too(store: BackupStore) -> None:
    seeded_repository(store)
    stale = store.create()
    touch_old(stale.path, days=RETENTION_DAYS + 2)

    store.purge_expired()

    assert not stale.path.exists()
    assert not stale.path.with_suffix(".json").exists()


def test_purge_respects_the_retention_window(store: BackupStore) -> None:
    seeded_repository(store)
    inside = store.create()
    touch_old(inside.path, days=RETENTION_DAYS - 1)

    assert store.purge_expired() == []
    assert inside.path.is_file()


def test_safety_copies_are_cleaned_by_the_same_retention(store: BackupStore) -> None:
    seeded_repository(store)
    created = store.create()
    store.restore(created.name)
    safety = [path for path in store.root.glob("safety-*.db")]
    assert safety
    for path in safety:
        touch_old(path, days=RETENTION_DAYS + 3)

    removed = store.purge_expired()

    assert sorted(path.name for path in safety) == sorted(removed)


@pytest.mark.parametrize(
    "name",
    [
        "../app.db",
        "..\\app.db",
        "app.db",
        "notes.txt",
        "app-2026-01-01.db",
        "safety-20260101-000000.db.exe",
        "",
    ],
)
def test_path_like_or_foreign_names_are_rejected(store: BackupStore, name: str) -> None:
    """文件名来自 HTTP 参数：先验形状，再验解析结果仍在备份目录内。"""
    seeded_repository(store)
    with pytest.raises(InvalidBackupNameError):
        store.verify(name)
    with pytest.raises(InvalidBackupNameError):
        store.restore(name)


# ---------------------------------------------------------------- 恢复


def test_restore_brings_the_history_back(store: BackupStore) -> None:
    repository = seeded_repository(store)
    created = store.create()
    session = repository.list_sessions_for_student(student_id="stu-backup")[0]
    repository.append_turn(
        session_id=session.id,
        user_content="备份之后写的一条",
        assistant_content="恢复之后应当消失",
        provider="local",
    )
    assert repository.count_messages(session.id) == 6

    result = store.restore(created.name)

    assert result["restored_from"] == created.name
    after = Repository(store.source_db)
    assert after.count_messages(session.id) == 4
    assert after.database.schema_version() == SCHEMA_VERSION
    assert [row.content for row in after.list_messages(session.id)][0] == "3x+5=20 怎么做"


def test_restore_keeps_a_safety_copy_of_what_it_replaced(store: BackupStore) -> None:
    repository = seeded_repository(store)
    created = store.create()
    session = repository.list_sessions_for_student(student_id="stu-backup")[0]
    repository.append_turn(
        session_id=session.id,
        user_content="恢复前的一条",
        assistant_content="应当留在安全副本里",
        provider="local",
    )

    result = store.restore(created.name)

    assert result["safety_copy"]
    safety = store.root / result["safety_copy"]
    assert safety.is_file()
    probe = Repository(safety)
    assert probe.count_messages(session.id) == 6


def test_restore_refuses_an_unverified_backup(store: BackupStore, monkeypatch: pytest.MonkeyPatch) -> None:
    seeded_repository(store)
    created = store.create()
    from app.backup.store import VerificationReport

    monkeypatch.setattr(
        BackupStore,
        "_inspect",
        lambda self, path: VerificationReport(False, "malformed", 0, {}, ("坏了",)),
    )

    with pytest.raises(BackupError) as caught:
        store.restore(created.name)

    assert "未通过校验" in caught.value.message
    refused = Repository(store.source_db)
    session = refused.list_sessions_for_student(student_id="stu-backup")[0]
    assert refused.count_messages(session.id) == 4, "被拒绝的恢复不能动到当前库"


def test_restore_refuses_while_another_process_holds_the_database(store: BackupStore) -> None:
    """后端还在跑就恢复 = 下次写库把恢复成果盖掉。必须拒绝。"""
    repository = seeded_repository(store)
    created = store.create()
    holder = sqlite3.connect(store.source_db)
    holder.isolation_level = None
    holder.execute("BEGIN IMMEDIATE")  # 模拟另一个进程持有写锁
    try:
        with pytest.raises(BackupError) as caught:
            store.restore(created.name)
        assert "停止后端" in caught.value.message
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert repository.database.table_names()


def test_restore_reports_a_missing_backup(store: BackupStore) -> None:
    """规范文件名但目录里没有：404 语义，不是"服务不可用"。"""
    seeded_repository(store)
    with pytest.raises(BackupNotFoundError):
        store.restore("app-19990101-000000.db")


# ---------------------------------------------------------------- 概要


def test_age_of_newest_drives_the_catch_up_decision(store: BackupStore) -> None:
    assert store.age_of_newest_seconds() is None
    seeded_repository(store)
    created = store.create()

    assert store.age_of_newest_seconds(now=time.time() + 3600) == pytest.approx(3600, abs=2)
    assert created.verified
