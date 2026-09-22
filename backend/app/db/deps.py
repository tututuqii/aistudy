"""FastAPI 依赖：应用配置、学生标识、数据仓库。

放在 `app/db` 而不是 `app/api`，是为了让「谁能拿到 Repository」这件事只有
一个入口；路由里不允许自己 new 一个 `Repository`。

关于配置来源
------------
这里**不**用 `Depends(get_settings)`。`get_settings()` 是从进程环境/`.env`
读出来的全局单例，而 `create_app(settings)` 允许注入另一份配置（测试就是这么
干的，用的是临时数据库）。所以 `create_app` 会把实际生效的配置放到
`app.state.settings`，依赖优先读它，读不到才回落到全局单例。
"""

from __future__ import annotations

import re

from fastapi import Depends, Request

from app.core.config import Settings, get_settings
from app.db.errors import InvalidStudentIdError
from app.db.repository import Repository

#: 学生标识请求头。V0.4 没有登录：前端首次打开生成一个随机 id 存在 localStorage，
#: 后端按需建行。这不是账号体系，只是「同一台设备/浏览器」的匿名标识。
STUDENT_ID_HEADER = "X-Student-Id"

#: 前端没带请求头时使用的默认学生（命令行 curl、旧版前端都走这里）
DEFAULT_STUDENT_ID = "local"

#: 允许的标识形态：字母数字与 `-` `_` `.` `:`，最长 64
_STUDENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


def get_app_settings(request: Request) -> Settings:
    """取当前应用实际生效的配置。"""
    settings = getattr(request.app.state, "settings", None)
    if isinstance(settings, Settings):
        return settings
    return get_settings()


def get_student_id(request: Request) -> str:
    """从请求头解析学生标识；缺省或为空时回落到默认学生。

    非法标识（超长、含特殊字符）直接 400，不静默改写——否则同一个学生会
    因为一次笔误被拆成两条记录。
    """
    raw = (request.headers.get(STUDENT_ID_HEADER) or "").strip()
    if not raw:
        return DEFAULT_STUDENT_ID
    if not _STUDENT_ID_PATTERN.match(raw):
        raise InvalidStudentIdError(
            f"{STUDENT_ID_HEADER} 只能是字母、数字与 - _ . : ，最长 64 位",
            details={"header": STUDENT_ID_HEADER, "length": len(raw)},
        )
    return raw


def get_repository(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> Repository:
    """取数据仓库。

    每个应用实例一份，挂在 `app.state` 上；`ensure_ready()` 幂等，
    所以即使用例没有走 lifespan（没有用 `with TestClient(...)`），
    第一个请求也会把表建好。
    """
    repository = getattr(request.app.state, "repository", None)
    if repository is None:
        repository = Repository(settings.database_file)
        repository.ensure_ready()
        request.app.state.repository = repository
    return repository
