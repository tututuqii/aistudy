r"""数据库备份 / 恢复命令行（V1.0）。

用法（在 `backend/` 目录下执行）：

```cmd
:: 看有哪些备份、每份当年是否校验通过
..\.venv\Scripts\python.exe -m app.backup list

:: 立刻备份一次（服务在跑也可以，用的是 SQLite 在线备份 API）
..\.venv\Scripts\python.exe -m app.backup create

:: 重新校验某一份备份（清单只说明"当时"，这条查的是"现在"）
..\.venv\Scripts\python.exe -m app.backup verify app-20260924-083000.db

:: 恢复某一份备份 —— **必须先停止后端服务**
..\.venv\Scripts\python.exe -m app.backup restore app-20260924-083000.db

:: 手动清理超过保留期的备份
..\.venv\Scripts\python.exe -m app.backup purge
```

`restore` 会拒绝在数据库被别的进程占用时动手（那意味着后端还在跑），
并在覆盖之前把当前的库复制成 `safety-*.db` 放进备份目录——
恢复错了还能退回去。备份目录、保留期与源库路径都来自 `Settings`，
命令行不接收任意路径参数，避免"手滑指定了 app.db 当备份目录"。
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from app.backup.errors import (
    BackupError,
    BackupNotFoundError,
    InvalidBackupNameError,
)
from app.backup.store import BackupStore
from app.core.config import get_settings


def _force_utf8_stdout() -> None:
    """Windows 控制台默认是 GBK，中文输出会乱码。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):  # pragma: no cover - 老环境兜底
        pass


def _build_store(backup_dir: str, database_path: str) -> BackupStore:
    settings = get_settings()
    return BackupStore(
        backup_dir=backup_dir or settings.backup_path,
        source_db=database_path or settings.database_file,
        retention_days=settings.backup_retention_days,
        verify=settings.backup_verify,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.backup",
        description="AI 学习助手的 SQLite 备份与恢复",
    )
    parser.add_argument(
        "action",
        choices=("list", "create", "verify", "restore", "purge"),
        help="要执行的动作",
    )
    parser.add_argument("name", nargs="?", default="", help="备份文件名（verify/restore 需要）")
    parser.add_argument("--backup-dir", default="", help="覆盖 BACKUP_DIR（排查用）")
    parser.add_argument("--database", default="", help="覆盖 DATABASE_PATH（排查用）")
    args = parser.parse_args(argv)

    _force_utf8_stdout()
    store = _build_store(args.backup_dir, args.database)

    try:
        output: Any = _dispatch(store, args.action, args.name)
    except (BackupError, InvalidBackupNameError, BackupNotFoundError) as exc:
        # 三类失败都要变成"可读的一行 + 退出码 1"，不是抛一个裸 traceback
        print(f"[失败] {exc.message}", file=sys.stderr)
        if exc.details:
            print(json.dumps(exc.details, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    print(json.dumps(output, ensure_ascii=False, indent=2, default=str))
    return 0


def _dispatch(store: BackupStore, action: str, name: str) -> Any:
    if action == "list":
        return {
            "backup_dir": str(store.root),
            "backups": [item.to_dict() for item in store.list(include_safety=True)],
        }
    if action == "create":
        created = store.create()
        return {
            "created": created.name,
            "size_bytes": created.size_bytes,
            "verified": created.verified,
        }
    if action == "purge":
        return {"removed": store.purge_expired(), "retention_days": store.retention_days}
    if not name:
        raise InvalidBackupNameError(f"{action} 需要备份文件名", details={"action": action})
    if action == "verify":
        return store.verify(name).to_dict()
    return store.restore(name)


if __name__ == "__main__":
    raise SystemExit(main())
