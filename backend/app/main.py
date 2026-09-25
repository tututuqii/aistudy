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
- `http://127.0.0.1:8000/api/sessions` 开始 / 结束学习、读取记录（V0.4）
- `http://127.0.0.1:8000/api/chat` 向本地 Qwen 提问（一次性返回；V0.6.6 起带教学链路）
- `http://127.0.0.1:8000/api/chat/stream` 同上，SSE 流式返回
- `http://127.0.0.1:8000/api/classify` 问题分类（V0.5，只读；V0.6.6 起也被聊天链路使用）
- `http://127.0.0.1:8000/api/sessions/{id}/teaching/reset` 重置教学状态（V0.6.3）
- `http://127.0.0.1:8000/api/mistake/workflows` 图片错题分析（V0.6.7）
- `http://127.0.0.1:8000/dashboard` 家长后台（V0.9 读画像，V1.0 起需家长登录）
- `http://127.0.0.1:8000/api/admin/*` 家长登录、配置页面与备份（V1.0）
- `http://127.0.0.1:8000/docs` 接口文档

数据库（SQLite）在进程启动时自动建表 / 升级，位置由 `DATABASE_PATH` 决定；
想不启动服务就检查数据库，执行 `python -m app.db`。
备份与恢复同样不启动服务就能做：`python -m app.backup list|create|verify|restore`。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.api import chat, classify, health, mistake, sessions, teaching
from app.api import admin
from app.api import profile
from app.admin.runtime import RuntimeSettingsStore
from app.admin.service import AdminAuthService
from app.backup import build_backup_store
from app.backup.scheduler import BackupScheduler
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.frontend import enable_unified_not_found, mount_frontend
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestContextMiddleware
from app.db.repository import Repository
from app.vision.images import ImageStore

logger = get_logger(__name__)

API_PREFIX = "/api"


def _serve_dashboard(application: FastAPI, settings: Settings) -> None:
    """把 `/dashboard` 指到家长后台页面。

    为什么是一条显式路由而不是只给静态文件：spec 要求的入口就是 `/dashboard`，
    而静态托管挂在 `/` 上、且**必须在所有路由之后 mount**——在这里显式声明
    一个页面路由，既满足路径要求，也不会抢静态资源的胃口（只认这一个路径）。
    `SERVE_FRONTEND=false` 时不注册（那时前端本来就不由后端提供）。
    """
    if not settings.serve_frontend:
        return
    dashboard_file = settings.frontend_path / "dashboard.html"

    @application.get("/dashboard", include_in_schema=False)
    async def dashboard() -> FileResponse:
        if not dashboard_file.is_file():  # pragma: no cover - 部署缺文件
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="家长后台页面不存在",
            )
        return FileResponse(dashboard_file)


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

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        """启动时把数据库准备好（建表 / 迁移），并清掉没有内容的空 Session。

        数据库路径在这里才真正落到磁盘——`create_app()` 本身不碰文件，
        所以导入模块、跑纯单元测试都不会产生副作用。
        """
        repository = Repository(settings.database_file)
        repository.ensure_ready()
        application.state.repository = repository
        logger.info(
            "数据库就绪：%s（schema v%d）",
            repository.database.path,
            repository.database.schema_version(),
        )

        # 「0 条记录 = 不存在」：一条消息都没有的 Session 没有任何内容可恢复，
        # 启动时全库清一次。运行期间短暂出现的空 Session（例如刚创建就遇上模型
        # 不可用、或被取消）会在下次启动时消失，不会越攒越多。
        purged = repository.purge_empty_sessions()
        if purged:
            logger.info("已清理 %d 个没有消息的空 Session", purged)

        # 错题图片是临时文件，生命周期取最小：确认进入引导后就被删掉。
        # 这里兜底清掉"传了图就直接关页面"留下的残留（超过 TTL 的那些）——
        # 与上面清空 Session 是同一个思路：启动时做一次，运行期自然收敛。
        image_store = ImageStore(
            settings.mistake_image_path,
            max_bytes=settings.mistake_image_max_bytes,
            ttl_seconds=settings.mistake_image_ttl_seconds,
        )
        stale = image_store.purge_expired()
        if stale:
            logger.info("已清理 %d 张过期的错题图片", stale)

        # --- V1.0：家长配置、后台凭据与自动备份 -------------------------
        # 配置快照必须在这里建好：请求路径只读内存，不每个请求去查一次库。
        runtime_store = RuntimeSettingsStore(repository, settings)
        _ = runtime_store.current  # 第一次读触发加载（非法值单项降级并告警）
        application.state.runtime_store = runtime_store

        admin_auth = AdminAuthService(repository=repository, settings=settings)
        application.state.admin_auth = admin_auth
        admin_auth.bootstrap_from_env()
        if not admin_auth.password_configured:
            logger.warning(
                "家长后台还没有设置密码：打开 /dashboard 由家长自己设一个 "
                "（或在 .env 里写 ADMIN_PASSWORD 后重启）"
            )

        scheduler: BackupScheduler | None = None
        if settings.backup_enabled:
            store = build_backup_store(settings)
            store.ensure_ready()
            application.state.backup_store = store
            scheduler = BackupScheduler(
                store, interval_seconds=settings.backup_interval_hours * 3600
            )
            application.state.backup_scheduler = scheduler
            scheduler.start()
            logger.info(
                "自动备份已启动：每 %.1f 小时一次，保留 %d 天",
                settings.backup_interval_hours,
                settings.backup_retention_days,
            )
        else:
            logger.warning("自动备份已关闭（BACKUP_ENABLED=false）——数据没有副本")

        try:
            yield
        finally:
            if scheduler is not None:
                await scheduler.stop()

    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "AI 学习伴侣后端服务（V1.0：家庭部署与集成验收——自动备份与恢复、"
            "家长密码与登录限速、家长配置页面（学生姓名与年级 / 云模型开关 / "
            "每日云端上限 / 默认回答长度 / 教学严格程度）；V0.9 学习画像与家长"
            "后台；V0.8 输入输出护栏；V0.7 Model Router 与云端兜底；V0.6.7 图片"
            "错题分析；V0.6.6 教学引擎接入问答生成；V0.5 问题分类器 + SQLite 会话"
            "记录 + SSE 流式聊天，非思考模式）。"
        ),
        docs_url="/docs",
        redoc_url=None,
        lifespan=lifespan,
    )

    # 依赖注入里要拿"当前应用实际生效的配置"，而不是全局 get_settings()
    application.state.settings = settings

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
    application.include_router(sessions.router, prefix=API_PREFIX)
    application.include_router(chat.router, prefix=API_PREFIX)
    application.include_router(classify.router, prefix=API_PREFIX)
    application.include_router(teaching.router, prefix=API_PREFIX)
    application.include_router(mistake.router, prefix=API_PREFIX)
    application.include_router(profile.router, prefix=API_PREFIX)
    application.include_router(admin.router, prefix=API_PREFIX)
    _serve_dashboard(application, settings)
    _serve_frontend(application, settings)

    logger.info("应用已创建：%s v%s", settings.app_name, settings.app_version)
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
