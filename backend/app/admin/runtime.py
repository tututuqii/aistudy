"""运行时配置（V1.0）：家长在配置页面上改的那几项**怎样真的生效**。

问题在于：`Settings` 是进程启动时从环境变量读出来的**冻结对象**，而家长是在
服务跑起来之后点"保存"的。要么重启进程（家庭场景里等于"叫家长去动电脑"），
要么把这层覆盖接进现有依赖。这里选后者，规则写清楚：

```text
环境变量 / .env   ←  默认值与"服务器级"密钥（API Key 仍然只能在这里）
数据库 app_settings ← 家长在页面上改的值，覆盖前者的**非密钥**部分
内存 RuntimeSettingsStore ← 上面两者合成后的快照，读取零 IO
```

三条纪律：

1. **密钥不经过这条通道**。`DEEPSEEK_API_KEY` 之类的秘密永远只从环境变量读，
   配置页面读不到、写不了它（spec：API Key 只能存在服务端环境变量中）。
2. **页面写入即刻生效**：`update()` 在同一个锁里写库并刷新内存快照，
   下一个请求就按新值装配模型客户端；不需要重启。
3. **读取路径不做 IO**。模型客户端与编排层每个请求都要用配置，
   所以这里读的是内存快照；只有启动与保存时碰数据库。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from typing import Any

from fastapi import Depends, Request

from app.admin.errors import InvalidSettingError
from app.admin.taxonomy import (
    ADMIN_PASSWORD_HASH_KEY,
    ANSWER_LENGTH_MAX_TOKENS,
    SETTING_SPECS_BY_KEY,
    normalize_setting,
)
from app.core.config import Settings
from app.core.logging import get_logger
from app.db.deps import get_app_settings
from app.db.repository import Repository
from app.teaching.taxonomy import TeachingStrictness

logger = get_logger(__name__)

__all__ = [
    "RuntimeSettings",
    "RuntimeSettingsStore",
    "get_runtime_store",
    "get_effective_settings",
]

#: 页面开关的取值 → 布尔。数据库里存字符串（SQLite 没有真正的布尔列）。
_TRUE = "true"


@dataclass(frozen=True)
class RuntimeSettings:
    """家长可改的那 6 项配置的一份**已校验**快照。

    取值全部是本模块规范化之后的形态：布尔就是布尔、整数就是整数、
    枚举就是成员名的小写。库里被手工塞进一个脏值时，那份快照会**单项按
    "未设置"处理**并记一条警告，而不是让配置页面整个打不开——
    家长在页面上重新保存一次就能修好它。
    """

    student_display_name: str = ""
    student_grade: str = ""
    cloud_enabled: bool = False
    cloud_daily_call_limit: int = 200
    answer_length: str = "standard"
    teaching_strictness: str = "standard"

    @property
    def strictness_member(self) -> TeachingStrictness:
        """交给教学包的是枚举成员，不是字符串（"枚举必须自己挡人"）。"""
        return TeachingStrictness[self.teaching_strictness.upper()]

    @property
    def max_tokens_override(self) -> int | None:
        """回答长度换算出的生成上限；`None` = 跟随 `LOCAL_LLM_MAX_TOKENS`。"""
        return ANSWER_LENGTH_MAX_TOKENS.get(self.answer_length)

    def as_public_dict(self) -> dict[str, Any]:
        """配置页面要读的样子。**永远不包含** `ADMIN_PASSWORD_HASH_KEY`。"""
        return {
            "student_display_name": self.student_display_name,
            "student_grade": self.student_grade,
            "cloud_enabled": self.cloud_enabled,
            "cloud_daily_call_limit": self.cloud_daily_call_limit,
            "answer_length": self.answer_length,
            "teaching_strictness": self.teaching_strictness,
        }


def _field_for(key: str) -> str:
    """配置项键名即字段名（两者刻意保持同名，见 `taxonomy.SETTING_SPECS`）。"""
    return key


def _python_value(key: str, normalized: str) -> Any:
    spec = SETTING_SPECS_BY_KEY[key]
    if spec.kind == "bool":
        return normalized == _TRUE
    if spec.kind == "int":
        return int(normalized)
    return normalized


def _env_defaults(settings: Settings) -> RuntimeSettings:
    """从启动配置里取出"环境变量已经说了的话"，作为未覆盖项的默认。

    只有这两项能被环境变量表达（`CLOUD_ENABLED` / `CLOUD_DAILY_CALL_LIMIT`）。
    区分"库里没写"与"库里写了默认值"很重要：不区分的话，家长从没碰过云端开关，
    却在页面上点了一次"保存姓名"，就会把 `.env` 里的 `CLOUD_ENABLED=true` 冲掉。
    """
    return RuntimeSettings(
        cloud_enabled=bool(settings.cloud_enabled),
        cloud_daily_call_limit=int(settings.cloud_daily_call_limit),
    )


class RuntimeSettingsStore:
    """`app_settings` 的读改写 + 内存快照（一个应用实例一份）。"""

    def __init__(self, repository: Repository, settings: Settings) -> None:
        self._repository = repository
        self._base = settings
        self._defaults = _env_defaults(settings)
        self._lock = threading.Lock()
        self._snapshot: RuntimeSettings | None = None
        #: 库里**显式写过**哪些键——没有的键沿用环境变量，而不是硬编码默认
        self._written: frozenset[str] = frozenset()

    # ------------------------------------------------------------ 读

    def _ensure_loaded(self) -> RuntimeSettings:
        if self._snapshot is not None:
            return self._snapshot
        with self._lock:
            if self._snapshot is not None:
                return self._snapshot
            stored = self._repository.list_app_settings()
            self._written = frozenset(
                key for key in stored if key != ADMIN_PASSWORD_HASH_KEY
            )
            self._snapshot = self._build(stored)
        return self._snapshot

    def _build(self, stored: dict[str, str]) -> RuntimeSettings:
        """按"库里显式写过的项优先、其余跟随环境变量、最后才是硬编码默认"合成。"""
        merged = RuntimeSettings(
            cloud_enabled=self._defaults.cloud_enabled,
            cloud_daily_call_limit=self._defaults.cloud_daily_call_limit,
        )
        for key, raw in stored.items():
            if key == ADMIN_PASSWORD_HASH_KEY or key not in SETTING_SPECS_BY_KEY:
                continue
            try:
                normalized = normalize_setting(key, raw)
            except InvalidSettingError:
                logger.warning("配置项取值非法，本项按未设置处理 | key=%s", key)
                continue
            merged = replace(merged, **{_field_for(key): _python_value(key, normalized)})
        return merged

    @property
    def current(self) -> RuntimeSettings:
        """内存快照（读取零 IO，供每个请求的装配路径使用）。"""
        return self._ensure_loaded()

    def effective_settings(self) -> Settings:
        """把运行时覆盖**应用到启动配置的一份副本**上，给模型装配层用。

        用 `model_copy` 而不是重新构造 `Settings`：构造函数会再去读一次环境变量
        与 `.env`，那样"页面上关掉了云端"可能被环境里残留的开关重新打开。
        覆盖值的类型与范围已在 `normalize_setting()` 里校验过。
        """
        runtime = self.current
        updates: dict[str, Any] = {"cloud_enabled": runtime.cloud_enabled}
        limit = runtime.cloud_daily_call_limit
        if limit != self._base.cloud_daily_call_limit:
            updates["cloud_daily_call_limit"] = limit
        tokens = runtime.max_tokens_override
        if tokens is not None:
            updates["local_llm_max_tokens"] = tokens
        return self._base.model_copy(update=updates)

    # ------------------------------------------------------------ 写

    def update(self, changes: dict[str, Any]) -> RuntimeSettings:
        """保存配置页面提交的改动（部分更新）。

        先**整份校验**再写库：三项里有一项非法就一项都不写，页面能拿到
        "哪一项不行"，而不是"改了一半"。
        """
        unknown = [key for key in changes if key not in SETTING_SPECS_BY_KEY]
        if unknown:
            raise InvalidSettingError(
                "不认识这些配置项",
                details={"keys": unknown, "allowed": sorted(SETTING_SPECS_BY_KEY)},
            )
        normalized = {key: normalize_setting(key, value) for key, value in changes.items()}
        with self._lock:
            for key, value in normalized.items():
                self._repository.put_app_setting(key, value)
            stored = self._repository.list_app_settings()
            self._written = frozenset(
                key for key in stored if key != ADMIN_PASSWORD_HASH_KEY
            )
            self._snapshot = self._build(stored)
            snapshot = self._snapshot
        logger.info("家长配置已更新 | keys=%s", sorted(normalized))
        return snapshot

    # ------------------------------------------------------------ 展示

    def describe(self) -> dict[str, Any]:
        """配置页面要的一张表：每一项的当前值 + 元数据（可选值、范围）。

        `source` 说明这个值是"家长在页面上设过的"还是"跟随环境变量的默认"——
        家长最容易被误导的就是"页面显示 false，但我 .env 里写的是 true"。
        """
        runtime = self.current
        values = runtime.as_public_dict()
        items = []
        for spec in SETTING_SPECS_BY_KEY.values():
            items.append(
                {
                    **spec.to_dict(),
                    "value": values[spec.key],
                    "source": "saved" if spec.key in self._written else "default",
                }
            )
        return {
            "items": items,
            "cloud": {
                "enabled": runtime.cloud_enabled,
                "api_key_configured": bool(self._base.deepseek_api_key.strip()),
                "ready": bool(
                    runtime.cloud_enabled and self._base.deepseek_api_key.strip()
                ),
            },
        }


# ---------------------------------------------------------------- FastAPI 依赖


def get_runtime_store(request: Request) -> RuntimeSettingsStore:
    """取当前应用的配置快照持有者（一份应用一个，挂在 `app.state` 上）。

    没有走 lifespan 的用法（单元测试里直接 `create_app()`）在第一次请求时补建，
    与 `get_repository` 同一个套路：`ensure_ready()` 幂等，所以补建是安全的。
    """
    store = getattr(request.app.state, "runtime_store", None)
    if isinstance(store, RuntimeSettingsStore):
        return store
    settings = get_app_settings(request)
    repository = getattr(request.app.state, "repository", None)
    if repository is None:  # pragma: no cover - 正常路径由 lifespan 建好
        repository = Repository(settings.database_file)
        repository.ensure_ready()
        request.app.state.repository = repository
    store = RuntimeSettingsStore(repository, settings)
    request.app.state.runtime_store = store
    return store


def get_effective_settings(
    request: Request,
    store: RuntimeSettingsStore = Depends(get_runtime_store),
) -> Settings:
    """启动配置 + 家长运行时覆盖之后的**实际生效**配置。

    模型装配层（`app.llm.provider`）用这个而不是 `get_app_settings`：
    "云模型启用或关闭""每日最大云端调用次数""默认回答长度"三项要能当场生效。
    其余不认识运行时配置的调用方（护栏开关、教学调试开关）继续用基础配置——
    那几项不在配置页面上，覆盖它们只会让"页面上看不到"的行为悄悄变化。
    """
    effective = store.effective_settings()
    request.state.effective_settings = effective
    return effective
