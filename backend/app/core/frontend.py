"""前端静态托管。

把 `frontend/` 挂在根路径，使前后端同源，浏览器不再发跨域请求。

两个细节必须处理，否则会破坏 API 的语义：

1. Starlette 的 `Mount("/")` 会连 `/api/...` 一起吃掉。这样一来
   「路径存在但方法不对」的请求（例如 `GET /api/chat`）会由静态文件接管并返回
   404，而不是应有的 405。所以这里用 `FrontendMount` 让 `/api` 前缀直接不匹配，
   交给 API 路由自己决定 404 / 405 / 422。
2. 一旦不再有通配挂载兜底，完全没匹配上的路径会落到 Starlette 默认的纯文本
   404。这里把 Router 的 `default` 换成抛 `HTTPException`，让它继续走
   `app.core.errors` 的统一错误结构。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, status
from starlette.exceptions import HTTPException
from starlette.routing import Match, Mount
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

#: API 路由前缀，本模块保证静态资源不会接管它
API_PREFIX = "/api"


class FrontendMount(Mount):
    """静态挂载，但不接管 `/api` 前缀。"""

    def matches(self, scope: Scope) -> tuple[Match, dict[str, Any]]:  # type: ignore[override]
        if scope.get("type") == "http" and str(scope.get("path", "")).startswith(
            API_PREFIX
        ):
            return Match.NONE, {}
        return super().matches(scope)


async def unified_not_found(scope: Scope, receive: Receive, send: Send) -> None:
    """Router 兜底：没有匹配到任何路由的请求也走统一错误结构。"""
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail="资源不存在"
    )


def mount_frontend(application: FastAPI, directory: Path) -> None:
    """把前端目录挂到根路径，并启用统一 404 兜底。"""
    static_app: ASGIApp = StaticFiles(directory=str(directory), html=True)
    application.router.routes.append(
        FrontendMount("/", app=static_app, name="frontend")
    )
    application.router.default = unified_not_found


def enable_unified_not_found(application: FastAPI) -> None:
    """不托管前端时，也要保证未匹配路径返回统一错误结构。"""
    application.router.default = unified_not_found
