"""家长后台的凭据服务（V1.0）：密码设置、登录限速与会话令牌。

四件事，全部留在一个类里，因为它们共享同一份状态：

1. **密码只存 scrypt 哈希**（`app.admin.password`），明文不落库、不落日志、
   不回显；
2. **没有默认密码**。没设置过时登录一律 409 `admin_password_not_configured`，
   必须由人先设一个——内置默认密码等于没有密码；
3. **登录限速**：`ADMIN_LOGIN_WINDOW_SECONDS` 内累计失败 `ADMIN_MAX_FAILED_LOGINS`
   次就锁到窗口滑过去（429）。计数在进程内存里——与 V0.7 的每日云端调用计数
   同一个取舍：单用户本地场景够用，重启清零这件事在 README 与代码里都写明，
   不假装它比实际更强；
4. **会话令牌**：登录成功换一枚随机令牌（`secrets.token_urlsafe`），有效期
   `ADMIN_SESSION_TTL_SECONDS`。令牌也只在进程内存里——服务重启后家长重新登录
   一次，比"为了持久化会话再引入一个签名密钥"更简单，也更不容易泄漏。

`bootstrap_from_env()` 是恢复通道：`.env` 里写了 `ADMIN_PASSWORD` 时，启动把它
哈希后覆盖入库（家长随后应当从 `.env` 删掉这一行）。密码忘了不用去动数据库文件。
"""

from __future__ import annotations

import secrets
import threading
import time
from collections import OrderedDict

from app.admin.errors import (
    AdminAuthError,
    AdminLockedError,
    AdminPasswordRequiredError,
    AdminPasswordWeakError,
)
from app.admin.password import (
    MIN_PASSWORD_CHARS,
    hash_password,
    looks_hashed,
    verify_password,
)
from app.admin.taxonomy import ADMIN_PASSWORD_HASH_KEY
from app.core.config import Settings
from app.db.repository import Repository
from app.core.logging import get_logger

logger = get_logger(__name__)

__all__ = ["ADMIN_TOKEN_HEADER", "AdminAuthService"]

#: 家长后台的鉴权请求头。刻意不用 Cookie：Cookie 会自动随请求发送，
#: 一个 CSRF 面就跟着来了；头只由前端脚本显式添加。
ADMIN_TOKEN_HEADER = "X-Admin-Token"

#: 同时在手的令牌上限（防止"反复登录撑爆内存"）。到上限时丢掉最旧的一枚。
_MAX_ACTIVE_TOKENS = 32


class AdminAuthService:
    """家长凭据与令牌的唯一持有者。

    一个应用实例一份，挂在 `app.state.admin_auth` 上——令牌与失败计数都必须是
    **进程内共享**的，每次请求新建一个对象会让限速形同虚设。
    """

    def __init__(self, *, repository: Repository, settings: Settings) -> None:
        self._repository = repository
        self._settings = settings
        self._lock = threading.Lock()
        #: 失败时间戳（单调时钟），滑窗内的都留着
        self._failures: list[float] = []
        #: 令牌 → 过期时刻（单调时钟）
        self._tokens: "OrderedDict[str, float]" = OrderedDict()

    # ------------------------------------------------------------ 密码状态

    @property
    def password_configured(self) -> bool:
        """数据库里是否已经有一份合法哈希。"""
        stored = self._repository.get_app_setting(ADMIN_PASSWORD_HASH_KEY)
        return bool(stored) and looks_hashed(stored)

    def bootstrap_from_env(self) -> bool:
        """`.env` 里给了 `ADMIN_PASSWORD` 时用它覆盖库里的哈希。

        返回是否真的写了。已经等于这个密码时不重写（每次启动都写一次哈希
        是没必要的磁盘写）。**任何情况下都不把密码本身写进日志。**
        """
        configured = self._settings.admin_password
        if not configured:
            return False
        if self.verify(configured):
            logger.info("家长密码已与 ADMIN_PASSWORD 一致，未改动")
            return False
        self.set_password(configured, enforce_strength=False)
        logger.info("已按 ADMIN_PASSWORD 重置家长密码（请随后从 .env 删除该行）")
        return True

    def set_password(self, password: str, *, enforce_strength: bool = True) -> None:
        """设置/修改家长密码。

        `enforce_strength=False` 只给 `bootstrap_from_env` 用：`.env` 是家长自己
        写的文件，那里出现一个 6 位密码不该让服务起不来（但仍然会记一条警告）。
        """
        if enforce_strength:
            reason = _weakness(password)
            if reason is not None:
                raise AdminPasswordWeakError(reason[0], details=reason[1])
        elif len(password) < MIN_PASSWORD_CHARS:
            logger.warning("ADMIN_PASSWORD 短于 %d 位，建议尽快在后台改一次", MIN_PASSWORD_CHARS)
        self._repository.put_app_setting(ADMIN_PASSWORD_HASH_KEY, hash_password(password))
        # 改密码意味着"旧令牌不再可信"：全部作废，所有人重新登录。
        with self._lock:
            self._tokens.clear()
            self._failures.clear()
        logger.info("家长密码已更新")

    # ------------------------------------------------------------ 校验与登录

    def verify(self, password: str) -> bool:
        """只校验、不发令牌（`bootstrap_from_env` 与恢复流程用）。"""
        stored = self._repository.get_app_setting(ADMIN_PASSWORD_HASH_KEY)
        if not stored or not looks_hashed(stored):
            return False
        return verify_password(password, stored)

    def retry_after_seconds(self, *, now: float | None = None) -> int:
        """还要等多久才重新允许尝试登录（0 = 现在就能试）。"""
        with self._lock:
            return self._locked_for(now or time.monotonic())

    def _locked_for(self, now: float) -> int:
        window = self._settings.admin_login_window_seconds
        self._failures = [t for t in self._failures if now - t < window]
        if len(self._failures) < self._settings.admin_max_failed_logins:
            return 0
        oldest = self._failures[0]
        remaining = window - (now - oldest)
        return max(1, int(remaining) + 1)

    def login(self, password: str) -> dict[str, object]:
        """校验密码并换一枚会话令牌。

        - 没设置过密码 → `AdminPasswordRequiredError`（409），并**计入失败次数**：
          攻击者反复试探一个还没初始化的后台同样要被打断；
        - 密码错 → `AdminAuthError`（401）；
        - 锁定期内 → `AdminLockedError`（429），连正确密码也先拒绝，
          否则限速就变成了"只挡猜错的那一半"。
        """
        now = time.monotonic()
        with self._lock:
            wait = self._locked_for(now)
        if wait:
            raise AdminLockedError(
                f"尝试次数过多，请 {wait} 秒后再试",
                details={"retry_after_seconds": wait},
            )
        if not self.password_configured:
            self._record_failure()
            raise AdminPasswordRequiredError(
                "还没有设置家长密码",
                details={"next_step": "open-dashboard-setup"},
            )
        if not self.verify(password or ""):
            self._record_failure()
            with self._lock:
                wait = self._locked_for(time.monotonic())
            if wait:
                raise AdminLockedError(
                    f"尝试次数过多，请 {wait} 秒后再试",
                    details={"retry_after_seconds": wait},
                )
            logger.warning("家长登录失败 | remaining_window_failures=%d", len(self._failures))
            raise AdminAuthError("密码不正确", details={"reason": "wrong_password"})

        ttl = self._settings.admin_session_ttl_seconds
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._failures.clear()
            self._prune_tokens(time.monotonic())
            self._tokens[token] = time.monotonic() + ttl
        logger.info("家长已登录 | ttl_seconds=%d", ttl)
        return {"token": token, "expires_in_seconds": ttl}

    def _record_failure(self) -> None:
        with self._lock:
            self._failures.append(time.monotonic())

    # ------------------------------------------------------------ 令牌

    def verify_token(self, token: str | None) -> bool:
        """令牌是否有效（存在、未过期）。"""
        if not token:
            return False
        now = time.monotonic()
        with self._lock:
            expires_at = self._tokens.get(token)
            if expires_at is None:
                return False
            if expires_at <= now:
                self._tokens.pop(token, None)
                return False
            return True

    def logout(self, token: str | None) -> None:
        """注销一枚令牌（幂等：不认识也当成功）。"""
        if not token:
            return
        with self._lock:
            self._tokens.pop(token, None)

    def _prune_tokens(self, now: float) -> None:
        """丢掉过期令牌；仍然超限就丢最旧的一枚。"""
        for stale in [t for t, exp in self._tokens.items() if exp <= now]:
            self._tokens.pop(stale, None)
        while len(self._tokens) >= _MAX_ACTIVE_TOKENS:
            self._tokens.popitem(last=False)

    # ------------------------------------------------------------ 状态概览

    def status(self) -> dict[str, object]:
        """给前端决定"显示登录框还是显示设置向导"用的最小信息。

        **不含**哈希、不含任何密码派生信息——只有一个布尔和倒计时秒数。
        """
        return {
            "password_configured": self.password_configured,
            "retry_after_seconds": self.retry_after_seconds(),
            "session_ttl_seconds": self._settings.admin_session_ttl_seconds,
            "min_password_chars": MIN_PASSWORD_CHARS,
        }


def _weakness(password: str) -> tuple[str, dict[str, object]] | None:
    """密码太弱时给出 (提示语, details)；合格返回 `None`。"""
    if len(password) < MIN_PASSWORD_CHARS:
        return (
            f"家长密码至少需要 {MIN_PASSWORD_CHARS} 位",
            {"min_chars": MIN_PASSWORD_CHARS, "length": len(password)},
        )
    if password.isdigit() and len(set(password)) < 3:
        return ("家长密码不能是这种连续重复的数字", {"reason": "repeated_digits"})
    if len(set(password)) == 1:
        return ("家长密码太单一，请换一个", {"reason": "single_character"})
    return None
