"""SQLite 自动备份（V1.0）：备份、校验、按保留期清理与恢复。

为什么用 SQLite 的**在线备份 API**（`Connection.backup`）而不是复制文件：
服务是常驻的，WAL 模式下 `app.db` 旁边随时可能有 `-wal` 侧车文件带着未落盘的
提交。直接 `copy app.db` 会拿到一个"缺了最近一段"的库，甚至是一个正在被写入的
不一致状态——这种备份在真正需要它的那天才会被发现是废的。在线备份 API 会在
一个一致的事务快照上逐页复制，是唯一对活库安全的做法。

三个动词，各自的判定标准写在这里：

- **可验证**：备份完成后立刻对新文件跑 `PRAGMA integrity_check`，并把
  "逐表行数 + 表结构版本 + 校验结论"写进同名 `.json` 清单。清单不是给人看的
  装饰：恢复前先看它，能立刻知道这份备份当年是不是完整的。
- **可恢复**：`restore()` 在覆盖之前一定先把当前库安全复制进备份目录
  （`safety-*.db`），并且只在备份文件校验通过时才动手。
- **只删自己放进去的东西**：清理只认备份目录里、**文件名严格匹配**
  `app-YYYYMMDD-HHMMSS.db` / `safety-…` 的过期文件，并且解析后的真实路径必须
  仍在该目录内。数据库本体、错题图片、别人放进这个目录的文件都不在删除范围内。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from app.backup.errors import BackupError, BackupNotFoundError, InvalidBackupNameError
from app.core.logging import get_logger
from app.db.schema import TABLES

logger = get_logger(__name__)

__all__ = ["BACKUP_NAME_PATTERN", "BackupFile", "BackupStore", "VerificationReport"]

#: 备份文件名格式。时间戳用**本地时间**（家长对着手机上的时间核对我才看得懂），
#: 但过期判定用文件的 mtime（单调、与时区无关），两者互不依赖。
#: `-N` 是同一秒内的第二份（手动连着点两次"现在备份"）：允许，但序号必须在
#: 命名规范**之内**——否则它会变成一个"存在却不被承认"的文件，既不进列表也不被清理。
BACKUP_NAME_PATTERN = re.compile(r"^app-(\d{8})-(\d{6})(?:-\d{1,2})?\.db$")
#: 恢复之前的安全副本：与备份同目录、同样受保留期清理，但不会被当成"一次备份"
SAFETY_NAME_PATTERN = re.compile(r"^safety-(\d{8})-(\d{6})(?:-\d{1,2})?\.db$")
_NAME_TIME = "%Y%m%d-%H%M%S"

#: `PRAGMA integrity_check` 通过时 SQLite 返回的那一行
_OK = "ok"

#: 备份的**临时名**后缀。带这个后缀的文件既不被列表承认、也不被清理认领
#: （`BACKUP_NAME_PATTERN` / `SAFETY_NAME_PATTERN` 都以 `\.db$` 结尾），
#: 所以"备份正在写"这件事对外是不可见的——这是 D-01 的核心：
#: 原先直接把 `.db` 写到最终名字下，家长在备份进行中的任何一刻打开页面，
#: 都会看到一个"存在但没有清单"的伪备份，被判成"未验证"。
_STAGING_SUFFIX = ".part"


@dataclass(frozen=True)
class VerificationReport:
    """一份备份的校验结论（可序列化，写进清单也发给接口）。"""

    ok: bool
    integrity: str
    schema_version: int
    row_counts: dict[str, int]
    problems: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "integrity": self.integrity,
            "schema_version": self.schema_version,
            "row_counts": self.row_counts,
            "problems": list(self.problems),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "VerificationReport":
        return cls(
            ok=bool(payload.get("ok", False)),
            integrity=str(payload.get("integrity", "")),
            schema_version=int(payload.get("schema_version", 0) or 0),
            row_counts={
                str(k): int(v) for k, v in (payload.get("row_counts") or {}).items()
            },
            problems=tuple(str(item) for item in payload.get("problems") or ()),
        )


@dataclass(frozen=True)
class BackupFile:
    """一个备份文件在目录里的样子（列表接口与清理逻辑都只认这个）。"""

    name: str
    path: Path
    created_at: str
    modified_at: float
    size_bytes: int
    safety_copy: bool = False
    report: VerificationReport | None = None

    @property
    def verified(self) -> bool:
        """有没有一份**结论为通过**的清单。没有清单 = 没验证过 = 不算可依赖。"""
        return self.report is not None and self.report.ok

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "created_at": self.created_at,
            "size_bytes": self.size_bytes,
            "safety_copy": self.safety_copy,
            "verified": self.verified,
            "schema_version": self.report.schema_version if self.report else None,
            "row_count_total": (
                sum(self.report.row_counts.values()) if self.report else None
            ),
        }


def _count_tables(path: Path) -> tuple[int, dict[str, int]]:
    """只读打开一个库文件，返回 (表结构版本, 逐表行数)。

    表名来自 `app.db.schema.TABLES` 常量、不是外部输入，所以拼进 SQL 没有注入面。
    以 `mode=ro` 打开：校验与列目录这些动作绝不能把 WAL 侧车文件写出来。
    """
    uri = f"{path.as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        version_row = connection.execute("PRAGMA user_version").fetchone()
        present = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        counts: dict[str, int] = {}
        for table in TABLES:
            if table not in present:
                continue
            row = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
            counts[table] = int(row[0]) if row else 0
        return int(version_row[0] if version_row else 0), counts
    finally:
        connection.close()


class BackupStore:
    """一个备份目录 + 一个源库 = 一份备份生命周期。

    构造它**不碰磁盘**；`ensure_ready()` 才建目录（与 `ImageStore` 同一套习惯，
    这样导入模块、跑纯单元测试都不会在工作区留下目录）。
    """

    def __init__(
        self,
        *,
        backup_dir: str | Path,
        source_db: str | Path,
        retention_days: int = 14,
        verify: bool = True,
    ) -> None:
        self._root = Path(backup_dir).expanduser()
        self._source = Path(source_db).expanduser()
        self._retention_seconds = max(1, int(retention_days)) * 24 * 3600
        self._verify = bool(verify)
        self._lock = threading.Lock()

    # ------------------------------------------------------------ 目录与路径

    @property
    def root(self) -> Path:
        return self._root

    @property
    def source_db(self) -> Path:
        return self._source

    @property
    def retention_days(self) -> int:
        return self._retention_seconds // 86400

    def ensure_ready(self) -> None:
        self._root.mkdir(parents=True, exist_ok=True)

    def _resolve(self, name: str) -> Path:
        """把文件名解析成"确实落在这个备份目录里"的路径。

        名字来自 HTTP 参数与磁盘列表，所以每次读取 / 删除**之前**都要重新确认：
        规范文件名、无路径分隔符、解析后仍是本目录的直接子文件。
        少一步确认，`../../app.db` 就能变成"删掉正在用的数据库"。
        """
        if not BACKUP_NAME_PATTERN.match(name) and not SAFETY_NAME_PATTERN.match(name):
            raise InvalidBackupNameError(
                "不是本程序生成的备份文件名", details={"name": name}
            )
        candidate = (self._root / name).resolve()
        root = self._root.resolve()
        if candidate.parent != root or not candidate.is_relative_to(root):
            raise InvalidBackupNameError("备份文件不在备份目录内", details={"name": name})
        return candidate

    def _manifest_path(self, backup_path: Path) -> Path:
        return backup_path.with_suffix(".json")

    # ------------------------------------------------------------ 备份

    def create(self, *, now: float | None = None) -> BackupFile:
        """在线备份当前库，随后立刻校验一次，**最后才把它发布成备份**。

        源库不存在时**不**创建空备份——那会产生一个"看起来备份成功了"的 0 行文件，
        真到恢复那天才发现里面什么都没有。这时如实报错。

        落盘顺序是这条路径的全部要点（D-01）：

        ```text
        ① 在 `app-….db.part` 上做在线备份        ← 对外不可见
        ② 对那个临时文件跑 integrity_check + 行数  ← 对外仍然不可见
        ③ 先写清单 `app-….json`（结论已经拿到了）
        ④ os.replace 把 .part 改名成 .db          ← 这一刻才"有一个备份"
        ```

        反过来（先有 `.db` 再补清单）就会留出一个真实的窗口：列表按 `.db` 认文件、
        按 `.json` 认结论，窗口里那份刚通过校验的备份被显示成"未验证"。
        清单在前、库在后，则最坏只是"有个还没落地的清单"——
        `list()` 只遍历 `.db`，看不见它，也就不会误报。
        命名与发布整段在 `self._lock` 里：同一秒两次备份要靠 `-N` 后缀分开，
        那一步本身也是"先查再写"，不锁就会有两个线程挑中同一个名字。
        """
        if not self._source.is_file():
            raise BackupError(
                "还没有数据库文件可备份", details={"source": str(self._source)}
            )
        self.ensure_ready()

        with self._lock:
            name = self._reserve_backup_name(now)
            target = self._resolve(name)
            staging = target.with_name(target.name + _STAGING_SUFFIX)
            try:
                source = sqlite3.connect(self._source, timeout=5.0)
                destination = sqlite3.connect(staging, timeout=5.0)
                try:
                    source.backup(destination)
                except sqlite3.Error as exc:
                    raise BackupError(
                        f"备份失败：{exc}", details={"source": str(self._source)}
                    ) from exc
                finally:
                    destination.close()
                    source.close()

                report = self._inspect(staging) if self._verify else None
                if report is not None and not report.ok:
                    # 校验不过就当场删掉并报错——留一个"存在但不可信"的文件，
                    # 比没有文件更危险：目录里看着有备份，家长就不会再点一次。
                    raise BackupError(
                        "备份文件未通过完整性检查，未保留",
                        details={"name": name, "problems": list(report.problems)},
                    )
                self._write_manifest(target, report)
                os.replace(staging, target)
            except OSError as exc:
                raise BackupError(
                    f"备份发布失败：{exc}", details={"name": name}
                ) from exc
            finally:
                self._discard_staging(staging)
                if not target.is_file():
                    self._manifest_path(target).unlink(missing_ok=True)
            logger.info("数据库已备份：%s（%d 字节）", name, target.stat().st_size)
            return self._describe(name, target, report)

    def _reserve_backup_name(self, now: float | None) -> str:
        """挑一个还没被占用的备份名（同一秒内的第二份带 `-N` 序号）。

        临时文件也占名字：上一次崩在这里留下的 `.part` 不该让这次的备份失败。
        """
        stamp = datetime.fromtimestamp(now if now is not None else time.time())
        base = stamp.strftime(_NAME_TIME)
        name = f"app-{base}.db"
        suffix = 1
        while self._name_taken(name):
            name = f"app-{base}-{suffix}.db"
            suffix += 1
        return name

    def _name_taken(self, name: str) -> bool:
        candidate = self._root / name
        return candidate.exists() or candidate.with_name(name + _STAGING_SUFFIX).exists()

    def _discard_staging(self, staging: Path) -> None:
        """收掉临时库和它在校验时可能被带出来的 WAL 侧车（`.part-wal` / `.part-shm`）。

        只删本方法刚写的那三个名字，不遍历目录、不猜别的文件。
        发布成功时 `.part` 已经被改名，这里就是空操作。
        """
        for path in (
            staging,
            staging.with_name(f"{staging.name}-wal"),
            staging.with_name(f"{staging.name}-shm"),
        ):
            try:
                path.unlink(missing_ok=True)
            except OSError:  # pragma: no cover - 被杀毒软件占住
                logger.warning("备份临时文件删不掉：%s", path.name)

    def _inspect(self, path: Path) -> VerificationReport:
        """对一份库文件跑 `integrity_check` 并统计行数。"""
        problems: list[str] = []
        uri = f"{path.as_uri()}?mode=ro"
        try:
            connection = sqlite3.connect(uri, uri=True, timeout=5.0)
        except sqlite3.Error as exc:  # pragma: no cover - 目录权限等环境问题
            return VerificationReport(False, f"open_failed:{type(exc).__name__}", 0, {}, ("无法打开备份文件",))
        try:
            rows = connection.execute("PRAGMA integrity_check").fetchall()
            integrity = str(rows[0][0]) if rows else "no_result"
            if integrity != _OK:
                problems.append(f"integrity_check 未通过：{integrity}")
            version, counts = _count_tables(path)
        except sqlite3.Error as exc:
            return VerificationReport(
                False, f"error:{type(exc).__name__}", 0, {}, ("读取备份内容失败",)
            )
        finally:
            connection.close()

        for table in TABLES:
            if table not in counts:
                problems.append(f"备份里没有 {table} 表")
        if version <= 0:
            problems.append("备份文件没有记录表结构版本")
        return VerificationReport(not problems, integrity, version, counts, tuple(problems))

    def _write_manifest(self, backup_path: Path, report: VerificationReport | None) -> None:
        """把校验结论落到同名 `.json`，**整体写完才换名**。

        清单不是"备份的附属记录"，它就是 `verified` 这个对外承诺本身，
        所以两处的顺序都要守住：

        1. `create()` 在**发布库之前**调它 —— 于是 `list()` 永远看不见
           "有库没清单"的半成品（D-01 修的正是这一刻）；
        2. 它自己走临时文件 + `os.replace` —— `verify()` 会重写一份**已经对外可见**
           的清单，直接 `write_text` 先截断再写，并发列表读到半截 JSON 时
           `_read_manifest` 按"读不出来"处理，那份备份就又变成"未验证"了。

        换名失败的残留是 `.json.part`：`list()` 只遍历规范 `.db` 名字，看不见它，
        所以它既不会被当成备份，也不会被清理误认。
        """
        if report is None:
            return
        payload = {"verified_at": datetime.now().isoformat(timespec="seconds"), **report.to_dict()}
        manifest = self._manifest_path(backup_path)
        staging = manifest.with_name(manifest.name + _STAGING_SUFFIX)
        staging.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.replace(staging, manifest)
        finally:
            staging.unlink(missing_ok=True)

    def _describe(
        self, name: str, path: Path, report: VerificationReport | None
    ) -> BackupFile:
        stat = path.stat()
        return BackupFile(
            name=name,
            path=path,
            created_at=datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
            modified_at=stat.st_mtime,
            size_bytes=stat.st_size,
            safety_copy=bool(SAFETY_NAME_PATTERN.match(name)),
            report=report,
        )

    # ------------------------------------------------------------ 清单

    def list(self, *, include_safety: bool = False) -> list[BackupFile]:
        """备份目录里的文件，新的在前。目录不存在 = 还没有备份（空列表，不报错）。"""
        if not self._root.is_dir():
            return []
        found: list[BackupFile] = []
        for entry in sorted(self._root.iterdir()):
            name = entry.name
            if not entry.is_file():
                continue
            is_backup = bool(BACKUP_NAME_PATTERN.match(name))
            is_safety = bool(SAFETY_NAME_PATTERN.match(name))
            if not (is_backup or (include_safety and is_safety)):
                continue
            found.append(self._describe(name, entry, self._read_manifest(entry)))
        # 按落盘时间新的在前；同一秒内的多份按序号大的在前（后写的更新）。
        found.sort(key=lambda item: (item.modified_at, item.name), reverse=True)
        return found

    def _read_manifest(self, backup_path: Path) -> VerificationReport | None:
        manifest = self._manifest_path(backup_path)
        if not manifest.is_file():
            return None
        try:
            return VerificationReport.from_dict(
                json.loads(manifest.read_text(encoding="utf-8"))
            )
        except (OSError, ValueError, TypeError):
            logger.warning("备份清单读不出来，按未验证处理：%s", manifest.name)
            return None

    def newest(self) -> BackupFile | None:
        items = self.list()
        return items[0] if items else None

    def age_of_newest_seconds(self, *, now: float | None = None) -> float | None:
        """距离上一次备份过了多久；从未备份过时返回 `None`。"""
        latest = self.newest()
        if latest is None:
            return None
        return max(0.0, (now if now is not None else time.time()) - latest.modified_at)

    def verify(self, name: str) -> VerificationReport:
        """重新校验一份备份（清单只说明"当时"，家长要核的是"现在"）。"""
        path = self._resolve(name)
        if not path.is_file():
            raise BackupNotFoundError("备份文件不存在", details={"name": name})
        report = self._inspect(path)
        self._write_manifest(path, report)
        return report

    # ------------------------------------------------------------ 清理

    def purge_expired(self, *, now: float | None = None) -> list[str]:
        """删除保留期之外的备份与它的安全副本，返回删掉的文件名。

        三条边界，一条都不可放宽：
        ① 只遍历备份目录；② 只删文件名严格匹配两种规范格式的文件；
        ③ 解析后的真实路径必须是本目录的直接子文件。
        数据库本体、错题图片目录、别人手动放进来的文件都不会被碰到。
        """
        if not self._root.is_dir():
            return []
        cutoff = (now if now is not None else time.time()) - self._retention_seconds
        removed: list[str] = []
        for entry in sorted(self._root.iterdir()):
            name = entry.name
            if not entry.is_file():
                continue
            if not (BACKUP_NAME_PATTERN.match(name) or SAFETY_NAME_PATTERN.match(name)):
                continue
            if entry.stat().st_mtime >= cutoff:
                continue
            path = self._resolve(name)
            try:
                path.unlink()
            except OSError:  # pragma: no cover - 文件被占用
                logger.warning("过期备份删除失败：%s", name)
                continue
            self._manifest_path(path).unlink(missing_ok=True)
            removed.append(name)
        if removed:
            logger.info(
                "已清理 %d 个超过 %d 天保留期的备份", len(removed), self.retention_days
            )
        return removed

    # ------------------------------------------------------------ 恢复

    def restore(self, name: str) -> dict[str, Any]:
        """用一份备份覆盖当前数据库（**先停服务**，见 README 与 `__main__`）。

        顺序是刻意的：校验 → 抢写锁确认没人用 → 把现在的库存成安全副本 →
        用在线备份 API 反向灌回去 → 再校验一遍落地的内容。

        为什么不是"删掉 app.db 再复制文件"：Windows 上只要还有任何一条连接开着
        （包括 `Database` 的守门连接）那个文件就删不掉，删不掉就等于恢复失败；
        而 SQLite 的在线备份 API 本来就支持"把另一个库整体覆盖进这个库"，
        走这条路不需要动文件，WAL 侧车也仍然一致。
        服务真在跑的情况另有 `_claim_source()` 挡着。
        """
        backup_path = self._resolve(name)
        if not backup_path.is_file():
            raise BackupNotFoundError("备份文件不存在", details={"name": name})
        report = self._inspect(backup_path)
        if not report.ok:
            raise BackupError(
                "备份文件未通过校验，拒绝用它覆盖当前数据库",
                details={"name": name, "problems": list(report.problems)},
            )
        if not self._source.is_file():
            raise BackupError(
                "目标数据库不存在，请直接用文件复制恢复",
                details={"source": str(self._source)},
            )
        self._claim_source()
        safety = self._safety_copy()
        self._copy_into_source(backup_path)
        landed = self._inspect(self._source)
        if not landed.ok:
            raise BackupError(
                "恢复后的数据库校验未通过，请把安全副本复制回去",
                details={
                    "safety": safety.name if safety else None,
                    "command": "python -m app.backup restore <安全副本文件名>",
                },
            )
        logger.warning(
            "数据库已从备份恢复：%s → %s（安全副本 %s）",
            name,
            self._source,
            safety.name if safety else "无",
        )
        return {
            "restored_from": name,
            "safety_copy": safety.name if safety else None,
            "row_counts": landed.row_counts,
            "schema_version": landed.schema_version,
        }

    def _copy_into_source(self, backup_path: Path) -> None:
        """把备份整体灌回当前库（在线备份 API 的反方向）。"""
        source = sqlite3.connect(f"{backup_path.as_uri()}?mode=ro", uri=True, timeout=5.0)
        target = sqlite3.connect(self._source, timeout=5.0)
        try:
            source.backup(target)
        except sqlite3.Error as exc:
            raise BackupError(
                f"恢复写入失败：{exc}",
                details={"source": str(backup_path), "target": str(self._source)},
            ) from exc
        finally:
            target.close()
            source.close()

    def _claim_source(self) -> None:
        """确认没有别的服务在写这个库（有的话直接拒绝恢复）。

        `BEGIN IMMEDIATE` 拿不到写锁就报 `database is locked`——那一定是后端进程
        还在跑。此时恢复会在服务下次写库时被 WAL 覆盖回去，必须拒绝而不是硬来。
        """
        try:
            connection = sqlite3.connect(self._source, timeout=1.0)
        except sqlite3.Error as exc:
            raise BackupError(
                f"无法打开目标数据库：{exc}", details={"source": str(self._source)}
            ) from exc
        try:
            connection.isolation_level = None
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("COMMIT")
        except sqlite3.Error as exc:
            raise BackupError(
                "数据库正被其他进程使用，请先停止后端再恢复备份",
                details={"source": str(self._source), "reason": type(exc).__name__},
            ) from exc
        finally:
            connection.close()

    def _safety_copy(self) -> BackupFile | None:
        """覆盖之前先把现在的库安全复制一份（它同样受保留期清理）。"""
        stamp = time.time()
        name = f"safety-{datetime.fromtimestamp(stamp).strftime(_NAME_TIME)}.db"
        try:
            target = self._resolve(name)
        except BackupError:  # pragma: no cover - 名字由本模块生成
            return None
        self.ensure_ready()
        if target.exists():
            return None
        source = sqlite3.connect(self._source, timeout=5.0)
        destination = sqlite3.connect(target, timeout=5.0)
        try:
            source.backup(destination)
        except sqlite3.Error as exc:  # pragma: no cover - 磁盘故障
            target.unlink(missing_ok=True)
            logger.warning("安全副本创建失败：%s", exc)
            return None
        finally:
            destination.close()
            source.close()
        return self._describe(name, target, self._inspect(target))
