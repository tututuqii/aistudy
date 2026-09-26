r"""独立验收：BK-01 / BK-02 / E2E#10 的真实执行脚本（不是 Mock）。

在**一个真的在跑的后端**上完成：启动补跑 → 家长手动备份 → 备份后继续写入 →
停服务 → 命令行恢复 → 再起服务核对。全程只用 SQLite 与 HTTP，不需要模型。

```cmd
cd backend
..\.venv\Scripts\python.exe tools\acceptance_backup_restore.py --admin-password 家长密码
```

退出码 0 = 全部核对通过；非 0 时打印每一条不一致的地方。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

BACKEND_ROOT = Path(__file__).resolve().parents[1]
VENV_PYTHON = BACKEND_ROOT.parent / ".venv" / "Scripts" / "python.exe"


class Check:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def add(self, name: str, ok: bool, evidence: str) -> None:
        self.items.append({"check": name, "ok": ok, "evidence": evidence})
        print(f"[{'PASS' if ok else 'FAIL'}] {name} · {evidence}")


def wait_health(base: str, tries: float = 60.0) -> bool:
    deadline = time.time() + tries
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=3.0).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    return False


def start_backend(env: dict[str, str], log: Path) -> subprocess.Popen[bytes]:
    handle = open(log, "ab")  # noqa: SIM115
    return subprocess.Popen(  # noqa: S603
        [str(VENV_PYTHON), "-m", "app.main"],
        cwd=str(BACKEND_ROOT),
        env={**os.environ, **env},
        stdout=handle,
        stderr=subprocess.STDOUT,
    )


def stop(process: subprocess.Popen[bytes]) -> None:
    process.terminate()
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:  # pragma: no cover
        process.kill()


def row_count(db: Path, table: str) -> int:
    connection = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=10)
    try:
        return int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    finally:
        connection.close()


def integrity(db: Path) -> str:
    connection = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=10)
    try:
        return str(connection.execute("PRAGMA integrity_check").fetchone()[0])
    finally:
        connection.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--admin-password", default="acceptance-bk-mima-2026")
    parser.add_argument("--db", default="data/acceptance-bk.db")
    parser.add_argument("--backup-dir", default="data/acceptance-bk-backups")
    args = parser.parse_args(argv)

    check = Check()
    db = (BACKEND_ROOT / args.db).resolve()
    backups = (BACKEND_ROOT / args.backup_dir).resolve()
    for suffix in ("", "-wal", "-shm"):
        Path(str(db) + suffix).unlink(missing_ok=True)
    for stale in backups.glob("app-*.db*"):
        stale.unlink(missing_ok=True)

    env = {
        "DATABASE_PATH": str(db),
        "BACKUP_DIR": str(backups),
        "BACKUP_ENABLED": "true",
        "BACKUP_INTERVAL_HOURS": "12",
        "BACKUP_RETENTION_DAYS": "14",
        "ADMIN_PASSWORD": args.admin_password,
        "SERVE_FRONTEND": "false",
        "LOG_LEVEL": "WARNING",
    }

    # 1) 启动补跑（BK-01）
    process = start_backend(env, BACKEND_ROOT / "data" / "acceptance-bk-backend.log")
    if not wait_health(args.base_url):
        print("后端没起来")
        stop(process)
        return 2
    listed = sorted(p.name for p in backups.glob("app-*.db"))
    check.add("BK-01 启动补跑", len(listed) == 1, f"备份目录={listed}")

    with httpx.Client(base_url=args.base_url, timeout=120) as client:
        token = client.post("/api/admin/login", json={"password": args.admin_password}).json()["token"]
        headers = {"X-Admin-Token": token}
        # 2) 备份之后继续写入（含一个完整回合的两条消息 + 教学状态）
        from app.db.repository import Repository

        repository = Repository(db)
        session = repository.create_session(student_id="stu-bk", subject="math").id
        for index in range(6):
            repository.append_turn(
                session_id=session,
                user_content=f"验收提问 {index}",
                assistant_content=f"验收回答 {index}",
                provider="acceptance",
            )
        repository.push_teaching_state(
            session_id=session,
            status="ACTIVE",
            strategy="GUIDED_PROBLEM_SOLVING",
            hint_level=2,
        )
        before = {
            table: row_count(db, table)
            for table in ("students", "sessions", "messages", "teaching_states", "learning_events", "app_settings")
        }
        check.add("BK-01 备份期间写入不损坏", integrity(db) == "ok", f"integrity=ok 行数={before}")

        # 手动备份必须发生在**有数据之后**，否则"恢复到备份那一刻"毫无信息量
        created = client.post("/api/admin/backups", headers=headers).json()
        check.add(
            "BK-01 家长手动备份并当场校验",
            bool(created.get("ok")) and bool(created.get("verified")),
            json.dumps(created, ensure_ascii=False)[:160],
        )

        # 备份之后又写了 4 条：恢复必须把它们退回去（这才叫"回到备份那一刻"）
        for index in range(2):
            repository.append_turn(
                session_id=session,
                user_content=f"备份之后 {index}",
                assistant_content=f"备份之后答 {index}",
                provider="acceptance",
            )
        after_backup_writes = row_count(db, "messages")
        check.add(
            "BK-02 备份后确实又写了数据",
            after_backup_writes == before["messages"] + 4,
            f"messages {before['messages']} → {after_backup_writes}",
        )

        # 挑"最新一份"必须按落盘时间，不能按文件名：同一秒的第二份叫
        # `app-…-HHMMSS-1.db`，而 `-`(0x2D) < `.`(0x2E)，按名字排序会把
        # **没有后缀的那一份**当成最新——那通常是启动补跑的空库快照，
        # 拿它去恢复就把刚写的数据退回去了（这里曾经真的这样错过一次）。
        # 排序键与产品侧 `BackupStore.list()` 保持一致：(mtime, 名字)。
        newest = max(
            backups.glob("app-*.db"),
            key=lambda path: (path.stat().st_mtime, path.name),
        ).name
        snapshot_rows = json.loads(
            (backups / newest.replace(".db", ".json")).read_text(encoding="utf-8")
        )["row_counts"]
        print(f"[信息] 将要恢复的备份：{newest}（行数 {snapshot_rows}）")

        # 3) 停服务 → 命令行恢复（BK-02）
        stop(process)
        restored = subprocess.run(  # noqa: S603
            [str(VENV_PYTHON), "-m", "app.backup", "restore", newest],
            cwd=str(BACKEND_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, **env},
            timeout=300,
        )
        check.add(
            "BK-02 命令行恢复退出码",
            restored.returncode == 0,
            (restored.stdout or restored.stderr).strip()[:200],
        )
        after = {
            table: row_count(db, table)
            for table in ("students", "sessions", "messages", "teaching_states", "learning_events", "app_settings")
        }
        check.add(
            "BK-02 恢复后回到备份时点",
            after["messages"] == snapshot_rows.get("messages")
            and after["messages"] == 12
            and after["messages"] < after_backup_writes,
            f"备份时={snapshot_rows.get('messages')} 恢复后={after['messages']} "
            f"（备份之后写过 {after_backup_writes} 条，那 4 条应被退回）",
        )
        check.add("BK-02 恢复后完整性", integrity(db) == "ok", integrity(db))
        check.add(
            "BK-02 恢复前留了安全副本",
            any(backups.glob("safety-*.db")),
            str([p.name for p in backups.glob("safety-*.db")]),
        )

        # 4) 再起服务：核心数据可读、家长登录仍有效（E2E#10）
        process = start_backend(env, BACKEND_ROOT / "data" / "acceptance-bk-backend.log")
        assert wait_health(args.base_url)
        messages = client.get(
            f"/api/sessions/{session}/messages", headers={"X-Student-Id": "stu-bk"}
        )
        # 令牌只在进程内存里：重启之后旧令牌必须失效，所以要重新登录一次
        stale_token = client.get("/api/profile/summary", headers=headers)
        check.add(
            "AU-05 重启后旧令牌失效",
            stale_token.status_code == 401,
            f"旧令牌访问画像 HTTP {stale_token.status_code}（期望 401）",
        )
        login_again = client.post("/api/admin/login", json={"password": args.admin_password})
        headers = {"X-Admin-Token": login_again.json().get("token", "")}
        check.add(
            "E2E#10 恢复后历史可读",
            messages.status_code == 200 and len(messages.json()["messages"]) == snapshot_rows.get("messages"),
            f"HTTP {messages.status_code}，读到 {len(messages.json().get('messages', []))} 条",
        )
        check.add("E2E#10 恢复后家长登录仍有效", login_again.status_code == 200, f"HTTP {login_again.status_code}")
        summary = client.get("/api/profile/summary", headers={**headers, "X-Student-Id": "stu-bk"})
        check.add(
            "E2E#10 恢复后画像仍可读",
            summary.status_code == 200,
            f"HTTP {summary.status_code}",
        )
        stop(process)

    passed = sum(1 for item in check.items if item["ok"])
    print("\n" + "=" * 62)
    print(f"BK 实测：{passed}/{len(check.items)} 通过")
    report = BACKEND_ROOT / "data" / "acceptance-backup-restore.json"
    report.write_text(json.dumps(check.items, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"证据：{report}")
    return 0 if passed == len(check.items) else 1


if __name__ == "__main__":
    sys.exit(main())
