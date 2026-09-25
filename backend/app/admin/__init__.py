"""家长权限与运行时配置（V1.0）。

四个模块，职责互不重叠：

- `taxonomy` —— 配置项的唯一词表（键名、可选值、中文标签、校验）；
- `password` —— scrypt 哈希与校验，明文不落库、不落日志；
- `service` —— 密码设置、登录限速、会话令牌；
- `runtime` —— 家长改的那几项**怎样生效**（快照 + 应用到启动配置的副本）；
- `deps` —— FastAPI 依赖：`require_admin` / `get_admin_auth` / `get_runtime_settings`；
- `errors` —— 结构化异常（全部覆写 `__init__`，见那里的说明）。

路由层只认 `deps` 与 `service`，不自己拼哈希、不自己读 `app_settings`。
"""

from __future__ import annotations

from app.admin.deps import ADMIN_TOKEN_HEADER, get_admin_auth, require_admin
from app.admin.errors import (
    AdminAuthError,
    AdminLockedError,
    AdminPasswordRequiredError,
    AdminPasswordWeakError,
    InvalidSettingError,
)
from app.admin.runtime import RuntimeSettings, RuntimeSettingsStore, get_runtime_store
from app.admin.service import AdminAuthService

__all__ = [
    "ADMIN_TOKEN_HEADER",
    "AdminAuthError",
    "AdminAuthService",
    "AdminLockedError",
    "AdminPasswordRequiredError",
    "AdminPasswordWeakError",
    "InvalidSettingError",
    "RuntimeSettings",
    "RuntimeSettingsStore",
    "get_admin_auth",
    "get_runtime_store",
    "require_admin",
]
