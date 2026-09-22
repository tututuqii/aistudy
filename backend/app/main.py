"""FastAPI 应用入口。

启动方式（在 `backend/` 目录下）：

```bash
python -m app.main
# 或
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

启动后：

- `http://127.0.0.1:8000/` 直接打开前端聊天页面（同源托管，推荐）
- `http://127.0.0.1:8000/api/health` 健康检查
- `http://127.0.0.1:8000/api/chat` 向本地 Qwen 提问（一次性返回）
- `http://127.0.0.1:8000/api/chat/stream` 同上，SSE 流式返回
- `http://127.0.0.1:8000/docs` 接口文档
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import chat, health
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.frontend import enable_unified_not_found, mount_frontend
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestContextMiddleware

logger = get_logger(__name__)

API_PREFIX = "/api"


def _serve_frontend(application: FastAPI, settings: Settings) -> None:
    """把前端静态页面挂到根路径，使前后端同源。

    同源之后浏览器不再发起跨域请求，可绕开各类浏览器扩展 / 安全软件
    对 localhost 跨端口请求的拦截。前端仍可完全独立启动（见 README），
    两条路径都支持。
    """
    enable_unified_not_found(application)

    if not settings.serve_frontend:
        logger.info("已关闭前端静态托管（SERVE_FRONTEND=false）")
        return

    frontend_dir = settings.frontend_path
    if not (frontend_dir / "index.html").is_file():
        logger.warning(
            "未找到前端页面 %s，本次只提供 API（设置 FRONTEND_DIR 可指定其他目录）",
            frontend_dir,
        )
        return

    # 必须最后挂载：这样 /api/*、/docs、/openapi.json 等先匹配，
    # 其余路径才落到静态文件。
    mount_frontend(application, frontend_dir)
    logger.info("前端已同源托管：%s -> /", frontend_dir)


def create_app(settings: Settings | None = None) -> FastAPI:
    """构建 FastAPI 应用实例。

    使用工厂函数便于测试传入自定义配置，避免全局状态污染。
    """
    settings = settings or get_settings()
    configure_logging(settings)

    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="AI 学习助手后端服务（V0.3：流式聊天，非思考模式）。",
        docs_url="/docs",
        redoc_url=None,
    )

    application.add_middleware(RequestContextMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )

    register_exception_handlers(application)

    application.include_router(health.router, prefix=API_PREFIX)
    application.include_router(chat.router, prefix=API_PREFIX)
    _serve_frontend(application, settings)

    logger.info(
        "应用已创建：%s v%s", settings.app_name, settings.app_version
    )
    return application


app = create_app()


def main() -> None:
    """以 `python -m app.main` 方式启动时的入口。"""
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.app_host,
        port=settings.app_port,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    main()
