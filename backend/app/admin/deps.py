"""FastAPI 依赖：家长身份（V1.0）。

`X-Admin-Token` 头（或 `Authorization: Bearer`）→ `AdminAuthService.verify_token`。
校验失败统一抛 `AdminAuthError`（401），由 `app.core.errors` 转成标准错误结构。

刻意**不**用 Cookie：Cookie 会被浏览器自动附带，那等于给后台每个写接口都开了
一个 CSRF 面。令牌放在 `sessionStorage` 里、由脚本显式加到请求头上，
关闭标签页就失效，这对"手机上给孩子用的设备"是最省事也最不容易出错的形态。

兼容 `Authorization: Bearer <token>` 是为了命令行验收时不用换工具：
`curl -H "Authorization: Bearer $TOKEN"` 与 `curl -H "X-Admin-Token: $TOKEN"` 等价。
"""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Request

from app.admin.errors import AdminAuthError
from app.admin.runtime import RuntimeSettingsStore, get_runtime_store
from app.admin.service import ADMIN_TOKEN_HEADER, AdminAuthService
from app.core.config import Settings
from app.db.deps import get_app_settings

__all__ = [
    "ADMIN_TOKEN_HEADER",
    "get_admin_auth",
    "get_runtime_settings",
    "require_admin",
]

_UNAUTHORIZED_MESSAGE = "需要家长身份，请先在后台登录"


def get_admin_auth(request: Request, settings: Settings = Depends(get_app_settings)) -> AdminAuthService:
    """取当前应用的家长凭据服务（一份应用一个）。

    挂在 `app.state` 上而不是每请求新建：令牌表与登录失败计数**必须**是共享的，
    每请求新建会让限速与登出都变成空操作。没走 lifespan 的用法在第一次请求补建
    （与 `get_repository` 同一套路）。
    """
    service = getattr(request.app.state, "admin_auth", None)
    if isinstance(service, AdminAuthService):
        return service
    repository = getattr(request.app.state, "repository", None)
    if repository is None:  # pragma: no cover - 正常路径由 lifespan 建好
        from app.db.repository import Repository

        repository = Repository(settings.database_file)
        repository.ensure_ready()
        request.app.state.repository = repository
    service = AdminAuthService(repository=repository, settings=settings)
    request.app.state.admin_auth = service
    return service


def presented_token(request: Request) -> str:
    """从请求里取出令牌（两个头任一，头名优先）。"""
    raw = (request.headers.get(ADMIN_TOKEN_HEADER) or "").strip()
    if raw:
        return raw
    authorization = (request.headers.get("Authorization") or "").strip()
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() == "bearer":
        return value.strip()
    return ""


def require_admin(
    request: Request, auth: AdminAuthService = Depends(get_admin_auth)
) -> dict[str, Any]:
    """要求调用方已经登录。

    返回值只有"这次是不是家长"这一个事实——路由不需要认识令牌本身，
    也不要把令牌再往下传（传下去就会出现在日志与错误详情里）。
    """
    if not auth.verify_token(presented_token(request)):
        raise AdminAuthError(_UNAUTHORIZED_MESSAGE, details={"reason": "no_valid_token"})
    return {"authenticated": True}


def get_runtime_settings(
    request: Request, store: RuntimeSettingsStore = Depends(get_runtime_store)
) -> Any:
    """取运行时配置快照（家长页面上那 6 项的当前值）。"""
    return store.current
