"""备份调度（V1.0）：让"自动备份"真的在后台发生。

一个随 FastAPI lifespan 启动的 asyncio 任务：

```text
启动 → 距上次备份已超过一个间隔？立刻补一次 → 之后每 N 小时一次 → 每次顺带清理过期
```

三条设计：

1. **补跑**（catch-up）：家用计算机会关机。只在"到点才跑"的调度器上，
   一周没开机就等于一周没有备份，而且没有任何提示。启动时先看一眼
   "最新一份备份多久了"，超期就当场补一份。
2. **备份失败不打断服务**：捕获后记警告，下一轮再试。学生正在问问题，
   不该因为磁盘写不进去而拿到 500。**但绝不静默**——警告日志与
   `GET /api/admin/backups` 里的 `last_error` 都留着，家长后台一眼看得见
   "上次成功是什么时候"。
3. **阻塞式 SQLite 调用一律走 `asyncio.to_thread`**（与 `Repository` 同一规矩），
   不把几十毫秒到几秒的复制跑在事件循环上。
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.backup.store import BackupFile, BackupStore
from app.core.logging import get_logger

logger = get_logger(__name__)

__all__ = ["BackupScheduler"]

#: 两轮备份之间最短也要歇这么久（秒）。防止"最新备份一直失败"变成紧密循环，
#: 把日志和磁盘刷满。
_MIN_TICK_SECONDS = 5.0


class BackupScheduler:
    """备份循环的所有者（一个应用实例一份，挂在 `app.state` 上）。"""

    def __init__(self, store: BackupStore, *, interval_seconds: float) -> None:
        self._store = store
        self._interval = max(_MIN_TICK_SECONDS, float(interval_seconds))
        self._task: asyncio.Task[None] | None = None
        self._last_error: str | None = None
        self._last_success: str | None = None

    @property
    def store(self) -> BackupStore:
        return self._store

    @property
    def interval_seconds(self) -> float:
        return self._interval

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    # ------------------------------------------------------------ 生命周期

    def start(self) -> None:
        """启动循环。重复调用不会起第二个任务。"""
        if self.running:
            return
        self._task = asyncio.create_task(self._loop(), name="database-backup")

    async def stop(self) -> None:
        """停止循环（进程收尾时调用；取消要原样吞掉，这是**我们主动**取消的）。"""
        task = self._task
        self._task = None
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def _loop(self) -> None:
        try:
            # 先补跑：距上次备份已超过一个间隔（或从来没有过）就立刻备一次。
            age = await asyncio.to_thread(self._store.age_of_newest_seconds)
            if age is None or age >= self._interval:
                await self.run_now(reason="startup")
            while True:
                await asyncio.sleep(self._interval)
                await self.run_now(reason="interval")
        except asyncio.CancelledError:
            logger.info("自动备份任务已停止")
            raise

    # ------------------------------------------------------------ 一次备份

    async def run_now(self, *, reason: str = "manual") -> dict[str, Any]:
        """执行一次备份 + 清理，返回给接口/日志看的概要。

        失败时不抛：`ok=False` + `error`。调用方（启动循环、家长后台的
        "现在备份一次"按钮）各自决定怎么显示——**但都不会因为备份失败而
        把学生的问答带崩**。
        """
        try:
            created: BackupFile = await asyncio.to_thread(self._store.create)
        except Exception as exc:  # noqa: BLE001 - 备份失败不许掀翻服务
            self._last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("自动备份失败（%s）：%s", reason, exc)
            return {"ok": False, "reason": reason, "error": self._last_error}
        try:
            removed = await asyncio.to_thread(self._store.purge_expired)
        except Exception as exc:  # noqa: BLE001 - 清理失败不影响这份备份已经成功
            removed = []
            logger.warning("过期备份清理失败：%s", exc)
        self._last_error = None
        self._last_success = created.name
        logger.info(
            "备份完成（%s）：%s，清理 %d 个过期文件", reason, created.name, len(removed)
        )
        return {
            "ok": True,
            "reason": reason,
            "name": created.name,
            "size_bytes": created.size_bytes,
            "verified": created.verified,
            "removed": removed,
        }

    def status(self) -> dict[str, Any]:
        """家长后台要的一行状态：上次成功、上次失败、间隔与保留期。"""
        age = None
        try:
            age = self._store.age_of_newest_seconds()
        except OSError:  # pragma: no cover - 目录不可读
            age = None
        return {
            "enabled": True,
            "interval_hours": round(self._interval / 3600, 2),
            "retention_days": self._store.retention_days,
            "running": self.running,
            "last_success": self._last_success,
            "last_error": self._last_error,
            "newest_age_hours": None if age is None else round(age / 3600, 2),
        }
