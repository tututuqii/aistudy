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
from app.backup.store import BACKUP_NAME_PATTERN, BackupFile, BackupStore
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


# -------------------------------------------- 发布顺序（缺陷 D-01 的修复）


def test_manifest_is_written_before_the_database_becomes_visible(
    store: BackupStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """清单必须先落地，`.db` 才能出现——顺序反过来就会留出一个真实的误报窗口。

    `list()` 用 `.db` 认文件、用同名 `.json` 认结论。备份与校验期间
    （真库越大这个窗口越长）如果 `.db` 已经在最终名字上，家长刷新页面就会看到
    一份"未验证"的备份——它其实马上就要通过了。
    """
    seeded_repository(store)
    observed: dict[str, bool] = {}
    real_replace = os.replace

    def spy_replace(src, dst, *args, **kwargs):  # noqa: ANN001
        target = Path(dst)
        if target.suffix == ".db":  # 清单那次换名不算，只看库被发布的那一刻
            observed["manifest_already_there"] = target.with_suffix(".json").is_file()
            observed["db_already_there"] = target.is_file()
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", spy_replace)
    created = store.create()

    assert created.verified is True
    assert observed["manifest_already_there"] is True, "发布那一刻清单还没写"
    assert observed["db_already_there"] is False, "库还没发布时最终名字上不该有文件"


def test_verify_rewrites_a_visible_manifest_without_a_readable_gap(
    store: BackupStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """家长点"校验一次"重写的是**已经对外可见**的清单，必须整体换名落地。

    原来那句 `write_text` 先截断再写：并发的那次 `list()` 读到半截 JSON 时
    `_read_manifest` 只能按"读不出来"处理，那份好端端的备份就瞬时变成"未验证"。
    """
    seeded_repository(store)
    created = store.create()
    replacements: list[tuple[str, str]] = []
    real_replace = os.replace

    def spy_replace(src, dst, *args, **kwargs):  # noqa: ANN001
        replacements.append((Path(src).name, Path(dst).name))
        return real_replace(src, dst, *args, **kwargs)

    manifest = created.path.with_suffix(".json")
    monkeypatch.setattr(os, "replace", spy_replace)
    report = store.verify(created.name)

    assert report.ok is True
    assert (manifest.name + ".part", manifest.name) in replacements, (
        f"清单必须是换名落地，而不是原地截断重写：{replacements}"
    )
    assert not list(store.root.glob("*.part")), "写完不该留下临时件"
    assert store.list()[0].verified is True


def test_a_backup_is_invisible_to_list_until_it_is_verified(
    store: BackupStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """校验进行中的那一刻：目录里**没有**任何可被列表承认的备份。

    这就是启动补跑那条用例原先偶发失败的形状——轮询看到 `.db` 出现就断言
    `verified`，而清单还没写。现在这一刻列表必须是空的。
    """
    seeded_repository(store)
    seen: dict[str, object] = {}
    real_inspect = BackupStore._inspect

    def spy_inspect(self: BackupStore, path: Path):  # noqa: ANN001
        report = real_inspect(self, path)
        seen["listed"] = [item.name for item in self.list()]
        seen["db_files"] = sorted(p.name for p in self.root.glob("*.db"))
        seen["staging_suffix"] = path.name.endswith(".part")
        return report

    monkeypatch.setattr(BackupStore, "_inspect", spy_inspect)
    created = store.create()

    assert seen["listed"] == [], "备份进行中的半成品不得出现在列表里"
    assert seen["db_files"] == []
    assert seen["staging_suffix"] is True
    assert store.list()[0].name == created.name
    assert store.list()[0].verified is True


def test_a_failed_backup_leaves_no_database_no_manifest_and_no_staging(
    store: BackupStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """失败路径要一个字节都不留：半成品、清单、`.part` 全都不许存在。"""
    seeded_repository(store)
    from app.backup.store import VerificationReport

    monkeypatch.setattr(
        BackupStore,
        "_inspect",
        lambda self, path: VerificationReport(False, "fake", 0, {}, ("注入的坏备份",)),
    )

    with pytest.raises(BackupError):
        store.create()

    assert store.list() == []
    assert list(store.root.iterdir()) == [], "失败后目录里不该留下任何文件"


def test_a_stale_part_file_blocks_nothing_and_is_never_listed(
    store: BackupStore,
) -> None:
    """上次崩在发布之前留下的 `.part`：不挡新的备份、不进列表、也不被清理认领。

    BK-04 的"只删规范命名文件"这条边界不因临时名而放宽——所以这里断言的是
    "它存在也完全无害"，而不是"会被回收"。
    """
    seeded_repository(store)
    store.ensure_ready()
    stale = store.root / "app-20200101-000000.db.part"
    stale.write_bytes(b"half a database")
    touch_old(stale, RETENTION_DAYS * 2)

    created = store.create()

    assert created.verified is True
    assert [item.name for item in store.list()] == [created.name]
    assert store.purge_expired() == [], "临时名不在清理的承认范围内"
    assert stale.is_file()


def test_concurrent_creates_never_share_a_file_name(store: BackupStore) -> None:
    """两个线程同一秒各备份一次：`-N` 序号那段是"先查再写"，必须整段在锁里。

    不加锁时两边都会算出同一个名字，后写完的那份会把前一份盖掉——
    列表上看到 2 份、其实只有 1 份，而且先返回的那条 `BackupFile` 描述的是
    一个已经被换掉的内容。
    """
    import threading
    from concurrent.futures import ThreadPoolExecutor

    seeded_repository(store)
    barrier = threading.Barrier(2)
    stamp = time.time()

    def one() -> BackupFile:
        barrier.wait()
        return store.create(now=stamp)

    with ThreadPoolExecutor(max_workers=2) as pool:
        files = [future.result() for future in (pool.submit(one), pool.submit(one))]

    names = sorted(item.name for item in files)
    assert len(set(names)) == 2, f"两份备份撞在同一个名字上：{names}"
    assert all(item.verified for item in files)
    assert all(item.report is not None and item.report.row_counts.get("sessions") == 1
               for item in files), "每份都得是写完并校验过的整份"
    assert len(store.list()) == 2
    assert not list(store.root.glob("*.part"))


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
