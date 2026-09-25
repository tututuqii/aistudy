"""备份相关的结构化异常（V1.0）。

`AppError` 的老规矩（V0.4 起反复踩过）：`AppError.__init__` 只认关键字参数，
不读子类的 `code` / `status_code` 类属性，所以直接继承的子类必须覆写 `__init__`。

503 而不是 500：备份失败**不是学生或家长的输入错误**，是这台机器的磁盘/权限/
锁状态出了问题，运维语义上属于"服务暂时不能提供这项能力"。
它同时也提醒我们：备份失败绝不能被吞掉——一个从不报错、其实一直没在备份的
自动备份，比没有自动备份更危险。
"""

from __future__ import annotations

from typing import Any

from fastapi import status

from app.core.errors import AppError

__all__ = ["BackupError", "BackupNotFoundError", "InvalidBackupNameError"]


class BackupError(AppError):
    """备份、校验、清理或恢复失败。"""

    code = "backup_failed"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message, code=self.code, status_code=self.status_code, details=details
        )


class InvalidBackupNameError(AppError):
    """文件名不是本程序生成的备份名（400：这是调用方给错了输入）。

    为什么不复用 `BackupError`（503）：把"家长输了 app.db"报成"服务不可用"，
    会让人以为磁盘坏了。形状不对就是请求不对。
    """

    code = "invalid_backup_name"
    status_code = status.HTTP_400_BAD_REQUEST

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message, code=self.code, status_code=self.status_code, details=details
        )


class BackupNotFoundError(AppError):
    """备份目录里没有这个文件（404）。"""

    code = "backup_not_found"
    status_code = status.HTTP_404_NOT_FOUND

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message, code=self.code, status_code=self.status_code, details=details
        )
