"""FastAPI 应用入口。

启动方式（在 `backend/` 目录下）：

```bash
python -m app.main
# 或
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import health
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestContextMiddleware

logger = get_logger(__name__)

API_PREFIX = "/api"


def create_app(settings: Settings | None = None) -> FastAPI:
    """构建 FastAPI 应用实例。

    使用工厂函数便于测试传入自定义配置，避免全局状态污染。
    """
    settings = settings or get_settings()
    configure_logging(settings)

    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="AI 学习助手后端服务（V0.1 骨架版本）。",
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
