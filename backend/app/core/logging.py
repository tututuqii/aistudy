"""统一日志配置。

原则：
- 日志只输出到标准输出，由外部（进程管理器 / 终端）决定落盘。
- 严禁记录密码、API Key、完整模型思考内容或多余的学生隐私。
"""

from __future__ import annotations

import logging
import sys

from app.core.config import Settings

LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# 这些第三方 logger 过于啰嗦，统一收敛到 WARNING。
NOISY_LOGGERS = ("uvicorn.access", "httpx", "httpcore")


def configure_logging(settings: Settings) -> None:
    """按配置初始化根 logger。重复调用是安全的（会清理已有 handler）。"""
    level = logging.getLevelName(settings.log_level)

    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(logging.Formatter(fmt=LOG_FORMAT, datefmt=DATE_FORMAT))

    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level)

    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)

    logging.getLogger(__name__).debug(
        "日志已初始化：level=%s", settings.log_level
    )


def get_logger(name: str) -> logging.Logger:
    """获取命名 logger。"""
    return logging.getLogger(name)


def mask_secret(value: str, *, keep: int = 4) -> str:
    """把密钥类字符串脱敏，供必须展示时使用。"""
    if not value:
        return ""
    if len(value) <= keep:
        return "*" * len(value)
    return f"{value[:keep]}{'*' * (len(value) - keep)}"
