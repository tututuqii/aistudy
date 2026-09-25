"""家长后台接口（V1.0）：登录、配置项与备份。

三组路由，全部围绕"家长"这个身份：

```text
/api/admin/status      登录页要看的（有没有设密码、还要等多久才能再试）
/api/admin/login       换一枚会话令牌
/api/admin/logout      交回令牌
/api/admin/password    首次设置 / 已登录后修改
/api/admin/settings    配置页面读写那 6 项
/api/admin/backups     备份列表 / 立刻备份一次 / 校验某一份
```

三条边界：

1. **除 `status` / `login` / 首次设密码之外，全部要求 `require_admin`**。
   学生端没有任何入口指向这里，直接敲 URL 也只会拿到 401。
2. **密钥不经过这里**。`DEEPSEEK_API_KEY` 只能来自服务端环境变量，
   这个接口读不到、也写不了它；能改的只有"开或关"和"每天最多几次"。
3. **响应里永远没有密码、哈希与令牌之外的凭据**。`status` 只回答
   "配没配、还能不能试"，不回答任何攻击者用得上的细节。

家长后台的**数据**（学习画像）仍然在 `/api/profile/*`，V1.0 起它们同样要求
家长身份——见 `app/api/profile.py`。
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, field_validator

from app.admin.deps import get_admin_auth, presented_token, require_admin
from app.admin.errors import AdminAuthError
from app.admin.runtime import RuntimeSettingsStore, get_runtime_store
from app.admin.service import AdminAuthService
from app.backup import build_backup_store
from app.backup.scheduler import BackupScheduler
from app.backup.store import BackupStore
from app.core.logging import get_logger
from app.db.deps import get_app_settings
from app.core.config import Settings

logger = get_logger(__name__)

router = APIRouter(tags=["admin"])


# ---------------------------------------------------------------- 请求 / 响应


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=128, description="家长密码")

    @field_validator("password")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("password 不能为空")
        return stripped


class PasswordRequest(BaseModel):
    password: str = Field(min_length=1, max_length=128, description="新的家长密码")

    @field_validator("password")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("password 不能为空")
        return stripped


class SettingsRequest(BaseModel):
    """配置页面的"保存"。只带要改的项，没带的保持原样。"""

    settings: dict[str, Any] = Field(
        description="键 → 新值；取值集合由 GET /api/admin/settings 的 items 自描述"
    )


class LoginResponse(BaseModel):
    token: str = Field(description="会话令牌，请放 sessionStorage，用 X-Admin-Token 头带上")
    expires_in_seconds: int
    token_header: str = "X-Admin-Token"


class AdminStatusResponse(BaseModel):
    password_configured: bool
    authenticated: bool
    retry_after_seconds: int
    session_ttl_seconds: int
    min_password_chars: int


class SettingsResponse(BaseModel):
    items: list[dict[str, Any]]
    cloud: dict[str, Any]
    student: dict[str, Any]
    teaching: dict[str, Any]


# ---------------------------------------------------------------- 内部


def _authenticated(request: Request) -> bool:
    auth = getattr(request.app.state, "admin_auth", None)
    if not isinstance(auth, AdminAuthService):
        return False
    return auth.verify_token(presented_token(request))


def _backup_scheduler(request: Request) -> BackupScheduler | None:
    return getattr(request.app.state, "backup_scheduler", None)


def _backup_store(request: Request, settings: Settings) -> BackupStore:
    """这个应用的备份目录（自动备份关掉时也照样能手动备份一次）。

    自动循环与"备份这个能力"是两件事：关掉 `BACKUP_ENABLED` 关的是后台那个
    定时器，不是把家长手动点一次"现在备份"也一起禁掉——那样"我没有副本"
    这件事就只能靠读配置文档来发现了。
    """
    scheduler = _backup_scheduler(request)
    if scheduler is not None:
        return scheduler.store
    store = getattr(request.app.state, "backup_store", None)
    if isinstance(store, BackupStore):
        return store
    store = build_backup_store(settings)
    store.ensure_ready()
    request.app.state.backup_store = store
    return store


# ---------------------------------------------------------------- 登录与密码


@router.get(
    "/admin/status",
    response_model=AdminStatusResponse,
    summary="家长后台状态（是否需要密码、是否已登录、是否被限速）",
    description=(
        "登录页打开时先问这一条，据此决定显示密码框还是设置向导。\n\n"
        "**没有默认密码**：第一次使用必须由家长自己设一个（`POST /api/admin/password`）。"
    ),
)
async def admin_status(
    request: Request, auth: AdminAuthService = Depends(get_admin_auth)
) -> AdminStatusResponse:
    status = auth.status()
    return AdminStatusResponse(
        **status, authenticated=_authenticated(request)
    )


@router.post(
    "/admin/login",
    response_model=LoginResponse,
    summary="家长登录（换取会话令牌）",
    description=(
        "密码正确返回 `token`，有效期由 `ADMIN_SESSION_TTL_SECONDS` 决定。\n\n"
        "失败：401 密码不正确；409 还没设置密码；429 尝试次数过多（`details.retry_after_seconds`）。\n\n"
        "令牌请放在 `sessionStorage`（关标签页即失效）并用 `X-Admin-Token` 头发送，"
        "**不要**放 Cookie：Cookie 会自动附带，等于给每个写接口开了 CSRF 面。"
    ),
)
async def admin_login(
    payload: LoginRequest, auth: AdminAuthService = Depends(get_admin_auth)
) -> LoginResponse:
    issued = auth.login(payload.password)
    return LoginResponse(**issued)


@router.post(
    "/admin/logout",
    summary="家长退出登录",
    description="交回令牌（幂等：令牌本来就无效时也返回成功）。",
)
async def admin_logout(
    request: Request, auth: AdminAuthService = Depends(get_admin_auth)
) -> dict[str, bool]:
    auth.logout(presented_token(request))
    return {"ok": True}


@router.post(
    "/admin/password",
    response_model=LoginResponse,
    summary="设置或修改家长密码",
    description=(
        "**首次设置**（还没有密码）时不需要登录：家庭场景里这一步由家长当面完成，"
        "整个服务也只监听 `127.0.0.1`/局域网。设置成功后直接返回一枚令牌。\n\n"
        "**已经有密码**时必须带有效令牌，否则 401——否则这道门锁等于没有。\n\n"
        "改完密码后旧令牌全部作废。响应与错误信息里都不包含密码本身。"
    ),
)
async def admin_set_password(
    payload: PasswordRequest,
    request: Request,
    auth: AdminAuthService = Depends(get_admin_auth),
) -> LoginResponse:
    had_password = auth.password_configured
    if had_password and not _authenticated(request):
        raise AdminAuthError(
            "修改家长密码需要先登录", details={"reason": "login_required"}
        )
    auth.set_password(payload.password)
    logger.info("家长密码已%s", "修改" if had_password else "首次设置")
    issued = auth.login(payload.password)
    return LoginResponse(**issued)


# ---------------------------------------------------------------- 配置页面


@router.get(
    "/admin/settings",
    response_model=SettingsResponse,
    summary="读取家长配置（配置页面用）",
    description=(
        "返回每一项的**当前值 + 元数据**（可选值、范围、默认值），"
        "页面据此渲染控件，不再抄第二份清单。\n\n"
        "`source` 说明这个值是家长设过的（`saved`）还是跟随环境变量的（`default`）。\n\n"
        "`cloud.ready` 才是“云端现在真的能用吗”——开关打开但没配密钥时它是 false。"
    ),
)
async def admin_get_settings(
    _identity: dict[str, Any] = Depends(require_admin),
    store: RuntimeSettingsStore = Depends(get_runtime_store),
    settings: Settings = Depends(get_app_settings),
) -> SettingsResponse:
    return _settings_response(store, settings)


@router.put(
    "/admin/settings",
    response_model=SettingsResponse,
    summary="保存家长配置（当场生效，不需要重启）",
    description=(
        "只带要改的项。先整份校验再落库：有一项非法就一项都不写。\n\n"
        "可改的就那 6 项：学生姓名、年级、云模型开关、每日最大云端调用次数、"
        "默认回答长度、教学严格程度。\n\n"
        "**教学严格程度只影响 Hint 升级节奏**（学生要卡几次才升一级），"
        "不替换 Teaching Engine，也不放宽“什么时候可以给完整答案”的门槛。"
    ),
)
async def admin_put_settings(
    payload: SettingsRequest,
    _identity: dict[str, Any] = Depends(require_admin),
    store: RuntimeSettingsStore = Depends(get_runtime_store),
    settings: Settings = Depends(get_app_settings),
) -> SettingsResponse:
    store.update(payload.settings)
    return _settings_response(store, settings)


def _settings_response(
    store: RuntimeSettingsStore, settings: Settings
) -> SettingsResponse:
    described = store.describe()
    runtime = store.current
    return SettingsResponse(
        items=described["items"],
        cloud={
            **described["cloud"],
            "daily_call_limit": runtime.cloud_daily_call_limit,
            "base_url": settings.cloud_base_url,
            "model": settings.cloud_model,
        },
        student={
            "display_name": runtime.student_display_name,
            "grade": runtime.student_grade,
        },
        teaching={"strictness": runtime.teaching_strictness},
    )


# ---------------------------------------------------------------- 备份


@router.get(
    "/admin/backups",
    summary="备份列表与自动备份状态",
    description=(
        "列出备份目录里的备份（新的在前），每条带“当年是否通过了完整性校验”。\n\n"
        "`restore` 给出恢复命令：恢复必须**先停止后端**，所以它是命令行动作，"
        "不提供 HTTP 接口——在服务还连着这个库的时候覆盖库文件，是给自己制造"
        "“看起来成功、其实没换上”的现场。"
    ),
)
async def admin_list_backups(
    request: Request,
    _identity: dict[str, Any] = Depends(require_admin),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    store = _backup_store(request, settings)
    scheduler = _backup_scheduler(request)
    backups = await asyncio.to_thread(store.list)
    return {
        "enabled": settings.backup_enabled,
        "backup_dir": str(store.root),
        "backups": [item.to_dict() for item in backups],
        "status": scheduler.status() if scheduler else None,
        "restore_hint": (
            "停止后端后执行：cd backend && ..\\.venv\\Scripts\\python.exe "
            "-m app.backup restore <备份文件名>"
        ),
    }


@router.post(
    "/admin/backups",
    summary="立刻备份一次",
    description=(
        "用 SQLite 在线备份 API 复制当前库（服务在跑也可以），随后立刻对"
        "新文件跑一次 `PRAGMA integrity_check` + 逐表行数核对。\n\n"
        "校验不通过时**当场删除**这个不可用的文件并报错——留一个“存在、"
        "但其实作废”的备份，比没有备份更危险。"
    ),
)
async def admin_create_backup(
    request: Request,
    _identity: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    store = _backup_store(request, get_app_settings(request))
    scheduler = _backup_scheduler(request) or BackupScheduler(
        store, interval_seconds=3600.0
    )
    # 没在跑的那个调度器只借用它的"执行一次"——失败处理（返回 ok=False 而不是
    # 把 OSError 抛成 500）与自动备份那条路径必须是同一份，不能各写一遍。
    return await scheduler.run_now(reason="manual")


@router.get(
    "/admin/backups/{name}/verify",
    summary="重新校验一份备份",
    description=(
        "清单只记录“当时”的结论，这条查的是“现在”：完整性检查 + 逐表行数。\n\n"
        "文件名必须是本程序生成的 `app-YYYYMMDD-HHMMSS.db`；带路径的一律拒绝。"
    ),
)
async def admin_verify_backup(
    name: str,
    request: Request,
    _identity: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    store = _backup_store(request, get_app_settings(request))
    report = await asyncio.to_thread(store.verify, name)
    return {"name": name, **report.to_dict()}
