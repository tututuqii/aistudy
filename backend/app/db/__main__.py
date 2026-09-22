r"""数据库初始化 / 检查命令行。

用法（在 `backend/` 目录下执行）：

```cmd
:: 建表 / 升级到最新结构，并打印概要
..\.venv\Scripts\python.exe -m app.db

:: 指定别的数据库文件（试跑、排查用）
..\.venv\Scripts\python.exe -m app.db --path D:\tmp\try.db
```

脚本是**幂等**的：重复执行不会重复建表，也不会改动已有数据。服务启动时
（`app.main` 的 lifespan）会自动做同样的事，所以正常情况下不需要手动跑它——
它的用途是「不启动服务就确认数据库状态」以及首次部署时预建库。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.core.config import get_settings
from app.db.database import Database
from app.db.schema import MIGRATIONS, SCHEMA_VERSION


def _force_utf8_stdout() -> None:
    """Windows 控制台默认是 GBK，中文输出会乱码。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):  # pragma: no cover - 老环境兜底
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.db",
        description="初始化 AI 学习助手的 SQLite 数据库（幂等）",
    )
    parser.add_argument(
        "--path",
        default="",
        help="数据库文件路径；留空则用配置项 DATABASE_PATH",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="只打印数据库路径，不打印概要 JSON",
    )
    args = parser.parse_args(argv)

    _force_utf8_stdout()

    path = Path(args.path).expanduser() if args.path else get_settings().database_file
    database = Database(path)

    try:
        database.ensure_ready()
        info = database.describe()
    except Exception as exc:  # noqa: BLE001 - CLI 需要把任何失败变成可读输出
        print(f"[失败] 数据库初始化未完成：{exc}", file=sys.stderr)
        return 1

    if args.quiet:
        print(info["path"])
        return 0

    print(f"数据库文件：{info['path']}")
    print(f"结构版本：v{info['schema_version']}（程序支持 v{SCHEMA_VERSION}）")
    print(f"迁移总数：{len(MIGRATIONS)}")
    print("表与行数：")
    for name, count in dict(info["tables"]).items():  # type: ignore[union-attr]
        print(f"  - {name}: {count} 行")
    if not info["tables"]:
        print("  （无）")
    print("概要：")
    print(json.dumps(info, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
