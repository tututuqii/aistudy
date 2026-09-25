"""应用配置。

所有配置统一从环境变量（可选 `.env` 文件）读取，禁止在代码中硬编码密钥。
本模块只负责读取与校验配置，不主动建立数据库连接、也不调用模型
（数据库在 `app.main` 的 lifespan 里按需初始化）。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app import __version__ as APP_VERSION

VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

#: 默认版本号。**唯一来源是 `app/__init__.py` 的 `__version__`**，
#: 这里只是取个别名——升版时只改那一处，避免两个数字各写一遍、然后漏掉一个
#: （`tests/test_config.py` 有一条用例守着「两者必须相等」）。
DEFAULT_VERSION = APP_VERSION

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_ROOT.parent
DEFAULT_FRONTEND_DIR = PROJECT_ROOT / "frontend"


class Settings(BaseSettings):
    """进程级配置对象，字段名即环境变量名（大小写不敏感）。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- 应用元信息 -------------------------------------------------------
    app_name: str = "AI 学习助手"
    app_version: str = DEFAULT_VERSION

    # --- 服务监听 ---------------------------------------------------------
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8000, ge=1, le=65535)

    # --- 日志 -------------------------------------------------------------
    log_level: str = "INFO"

    # --- 数据库（V0.4 起真正使用：students / sessions / messages） ----------
    # 相对路径按 backend/ 解析，见 database_file 属性。
    database_path: str = "data/app.db"

    # --- 本地模型：由 llama-server 提供 OpenAI-compatible 接口（V0.2 起真正使用） ---
    local_llm_base_url: str = "http://127.0.0.1:8080/v1"
    local_llm_model: str = "Qwen3.5-4B-Q4_K_M"
    local_llm_timeout_seconds: float = Field(default=120.0, gt=0, le=600)
    local_llm_max_tokens: int = Field(default=1024, ge=1, le=8192)
    local_llm_temperature: float = Field(default=0.7, ge=0, le=2)
    # 仅当 llama-server 以 --api-key 启动时才需要；密钥只存服务端环境变量
    local_llm_api_key: str = ""

    # --- 云端兜底（V0.2 仅预留；V0.7 起由 Model Router 真正使用） -----------
    deepseek_api_key: str = ""

    # --- Model Router 与云端 fallback（V0.7） -------------------------------
    # 云端总开关：false（默认）时一切任务只走本地，路由器直接给 LOCAL，
    # 行为与 V0.6 完全一致。打开**且**配置了密钥才真的会兜底。
    cloud_enabled: bool = False
    # 云端 OpenAI-compatible 地址与文本模型（默认 DeepSeek）。
    cloud_base_url: str = "https://api.deepseek.com/v1"
    cloud_model: str = "deepseek-chat"
    # 云端视觉模型：**留空 = 云端不支持图片**。此时路由器把带图任务钉在本地，
    # 绝不把图片发给不支持的模型；配置后（任何多模态 OpenAI-compatible 模型）
    # 错题识别失败 / 置信度低 / 没认出题时才能走云端视觉兜底。
    cloud_vision_model: str = ""
    # 云端调用超时（两个数据块之间的最大间隔，与本地同一语义）。
    cloud_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    # 云端瞬时故障（超时 / 上游 5xx）的最大重试次数，0 表示不重试。
    cloud_max_retries: int = Field(default=1, ge=0, le=5)
    # 每日云端调用上限（0 = 不限制）。计数在进程内存里，重启清零——
    # 单用户本地场景足够，也不为此引入新的持久化状态。
    cloud_daily_call_limit: int = Field(default=200, ge=0)
    # 本地总开关：false 且云端可用时，一切任务直接走云端
    #（验收项"关闭本地模型后自动使用 cloud"）。
    local_llm_enabled: bool = True

    # --- Guard 安全层（V0.8） ------------------------------------------------
    # 输入/输出护栏总开关：false 时完全放行（用于对照测试；生产保持 true）。
    guard_enabled: bool = True
    # 输出护栏 REWRITE（重新生成）的最大次数；仍不过就返回安全错误。
    guard_max_rewrites: int = Field(default=1, ge=0, le=3)

    # --- 教学调试元数据（V0.6.6） ------------------------------------------
    # 打开后，聊天响应会额外带一段教学决策元数据（策略 / 提示等级 / 是否允许
    # 最终答案 / 原因码），供开发与人工验收核对。
    # **默认关闭**：学生正式 UI 不显示这些内部抽象。
    teaching_debug: bool = False

    # --- 错题分析（V0.6.7） ------------------------------------------------
    # 视觉识别总开关。关闭时上传图片会得到明确的 `vision_unavailable`
    # （"需要重新上传或人工确认"），而不是静默失败——本机没装 mmproj、
    # 或想跑纯文本模式时把它关掉。
    vision_enabled: bool = True

    # 识别结果的低置信度阈值：低于它的题目会在界面上提示"识别可能不准，请核对"。
    # 不阻断流程——**确认权始终在学生手里**，阈值只影响提示强度。
    vision_low_confidence_threshold: float = Field(default=0.6, ge=0, le=1)

    # 错题图片的临时目录（相对路径按 backend/ 解析，与 DATABASE_PATH 同一规则）。
    # 图片只在"识别 → 等待确认"这段窗口内存在，确认进入引导后即被删除。
    mistake_image_dir: str = "data/mistake_images"

    # 单张错题图片的大小上限。手机直出照片通常 2～5 MB，10 MB 留出余量。
    mistake_image_max_bytes: int = Field(
        default=10 * 1024 * 1024, ge=1024, le=64 * 1024 * 1024
    )

    # 未被确认的图片最多保留多久（秒）。兜底清理"传了图就关页面"的残留。
    mistake_image_ttl_seconds: int = Field(default=2 * 60 * 60, ge=60)

    # --- 家长权限（V1.0） -------------------------------------------------
    # 可选的**引导 / 恢复**入口：在 `.env` 里写一次 `ADMIN_PASSWORD`，服务启动时
    # 把它哈希后写进数据库，随后应当从 `.env` 删掉（数据库里只有 scrypt 哈希）。
    # 之所以保留这条路：家长密码忘了时，改 `.env` 重启即可重新拿到后台，
    # 不必去动数据库文件。
    # `repr=False`：这个字段不该出现在 `repr(settings)` / 日志里。
    admin_password: str = Field(default="", repr=False)
    # 家长后台一次登录换到的令牌能用多久（秒）。令牌只在进程内存里，
    # 重启后所有人重新登录——家庭场景里这比"签名密钥要持久化"更简单可靠。
    admin_session_ttl_seconds: int = Field(default=2 * 60 * 60, ge=60, le=86400)
    # 防暴力：`admin_login_window_seconds` 内最多允许失败这么多次。
    admin_max_failed_logins: int = Field(default=5, ge=1, le=25)
    admin_login_window_seconds: int = Field(default=15 * 60, ge=60, le=86400)

    # --- 数据备份（V1.0） -------------------------------------------------
    # 自动备份总开关：启动时若距今超过间隔就补一次，之后按间隔循环。
    backup_enabled: bool = True
    # 备份目录（相对路径按 `backend/` 解析，与 DATABASE_PATH 同一规则）。
    # **清理只认这个目录里符合命名规范的文件**，别的任何东西都不碰。
    backup_dir: str = "data/backups"
    # 两次备份之间的最小间隔（小时）。
    backup_interval_hours: float = Field(default=12.0, gt=0, le=720)
    # 保留期（天）。家庭场景按 spec 取 14 或 30。
    backup_retention_days: int = Field(default=14, ge=1, le=365)
    # 备份完成后是否立刻对新文件跑一次 `PRAGMA integrity_check` + 行数核对。
    backup_verify: bool = True

    # --- 跨域（前端独立端口启动时需要） ------------------------------------
    cors_allow_origins: str = "*"

    # --- 前端静态托管（同源模式，可彻底避免浏览器跨域限制） ----------------
    serve_frontend: bool = True
    frontend_dir: str = ""

    @field_validator("log_level")
    @classmethod
    def _normalize_log_level(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in VALID_LOG_LEVELS:
            raise ValueError(
                f"LOG_LEVEL 必须是 {', '.join(VALID_LOG_LEVELS)} 之一，当前为 {value!r}"
            )
        return normalized

    @field_validator(
        "app_host",
        "database_path",
        "local_llm_base_url",
        "local_llm_model",
        "mistake_image_dir",
        "backup_dir",
    )
    @classmethod
    def _strip_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("配置项不能为空字符串")
        return stripped

    @property
    def frontend_path(self) -> Path:
        """前端静态目录的绝对路径。

        未显式配置 `FRONTEND_DIR` 时，按仓库结构自动定位到 `<仓库根>/frontend`，
        这样把 `backend/` 单独部署出去时也不会因为相对路径而找错目录。
        """
        configured = self.frontend_dir.strip()
        if configured:
            return Path(configured).expanduser().resolve()
        return DEFAULT_FRONTEND_DIR

    @property
    def database_file(self) -> Path:
        """数据库文件的绝对路径。

        与 `frontend_path` 同理：相对路径按 `backend/` 解析，而不是按进程的
        当前工作目录——否则从仓库根启动和从 `backend/` 启动会写出两个库。
        """
        raw = Path(self.database_path).expanduser()
        if raw.is_absolute():
            return raw
        return (BACKEND_ROOT / raw).resolve()

    @property
    def mistake_image_path(self) -> Path:
        """错题图片临时目录的绝对路径。

        与 `database_file` 完全相同的解析规则：相对路径按 `backend/` 解析，
        不从进程的当前工作目录算——否则从仓库根启动和从 `backend/` 启动
        会把图片写到两个地方，清理时就会漏。
        """
        raw = Path(self.mistake_image_dir).expanduser()
        if raw.is_absolute():
            return raw
        return (BACKEND_ROOT / raw).resolve()

    @property
    def backup_path(self) -> Path:
        """备份目录的绝对路径。

        与 `mistake_image_path` 完全相同的解析规则：相对路径按 `backend/` 解析。
        备份清理会**删除**文件，所以这个路径必须由配置统一给出、只解析一次——
        让清理逻辑自己去拼路径，就有了"删错目录"的面。
        """
        raw = Path(self.backup_dir).expanduser()
        if raw.is_absolute():
            return raw
        return (BACKEND_ROOT / raw).resolve()

    @property
    def cors_origins_list(self) -> list[str]:
        """把逗号分隔的 CORS 配置解析为列表。"""
        raw = self.cors_allow_origins.strip()
        if not raw or raw == "*":
            return ["*"]
        return [item.strip() for item in raw.split(",") if item.strip()]

    @property
    def deepseek_enabled(self) -> bool:
        """是否配置了云端兜底密钥（本版本仅用于健康信息展示，不做任何调用）。"""
        return bool(self.deepseek_api_key.strip())

    @property
    def cloud_ready(self) -> bool:
        """云端兜底是否真的可用：显式开关打开 **且** 已配置密钥。

        只看开关不看密钥（或只看密钥不看开关）都会让"关掉云端"变成空话。
        """
        return self.cloud_enabled and bool(self.deepseek_api_key.strip())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """获取进程级单例配置。测试中如需覆盖，先调用 `get_settings.cache_clear()`。"""
    return Settings()
