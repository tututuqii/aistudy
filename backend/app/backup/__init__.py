"""SQLite 自动备份（V1.0）。

- `store` —— 备份 / 校验 / 保留期清理 / 恢复（纯同步，调用方负责挪进线程）；
- `scheduler` —— lifespan 里的循环任务（补跑 + 定期 + 失败不掀桌）；
- `errors` —— `BackupError`（503）；
- `__main__` —— 命令行：`python -m app.backup list|create|verify|restore`。

配置来自 `Settings`：`BACKUP_ENABLED` / `BACKUP_DIR` / `BACKUP_INTERVAL_HOURS`
/ `BACKUP_RETENTION_DAYS` / `BACKUP_VERIFY`。
"""

from __future__ import annotations

from app.backup.errors import BackupError
from app.backup.scheduler import BackupScheduler
from app.backup.store import BackupFile, BackupStore, VerificationReport
from app.core.config import Settings

__all__ = [
    "BackupError",
    "BackupFile",
    "BackupScheduler",
    "BackupStore",
    "VerificationReport",
    "build_backup_store",
]


def build_backup_store(settings: Settings) -> BackupStore:
    """按配置装配备份目录与源库（相对路径的解析规则与数据库本体完全一致）。"""
    return BackupStore(
        backup_dir=settings.backup_path,
        source_db=settings.database_file,
        retention_days=settings.backup_retention_days,
        verify=settings.backup_verify,
    )
