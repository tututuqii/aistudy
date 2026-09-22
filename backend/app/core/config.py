"""应用配置。

所有配置统一从环境变量（可选 `.env` 文件）读取，禁止在代码中硬编码密钥。
本版本仅建立配置系统，不连接数据库、不调用任何模型。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

DEFAULT_VERSION = "0.1.0"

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

    # --- 数据库（本版本仅预留，不创建任何业务表） --------------------------
    database_path: str = "data/app.db"

    # --- 本地模型：由 llama-server 提供 OpenAI-compatible 接口（V0.2 起真正使用） ---
    local_llm_base_url: str = "http://127.0.0.1:8080/v1"
    local_llm_model: str = "Qwen3.5-4B-Q4_K_M"
    local_llm_timeout_seconds: float = Field(default=120.0, gt=0, le=600)
    local_llm_max_tokens: int = Field(default=1024, ge=1, le=8192)
    local_llm_temperature: float = Field(default=0.7, ge=0, le=2)
    # 仅当 llama-server 以 --api-key 启动时才需要；密钥只存服务端环境变量
    local_llm_api_key: str = ""

    # --- 云端兜底（仅预留，V0.2 不发起任何云端调用） -----------------------
    deepseek_api_key: str = ""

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

    @field_validator("app_host", "database_path", "local_llm_base_url", "local_llm_model")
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


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """获取进程级单例配置。测试中如需覆盖，先调用 `get_settings.cache_clear()`。"""
    return Settings()
