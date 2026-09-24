"""配置系统自动测试。"""

from __future__ import annotations

import pytest

from app import __version__ as PACKAGE_VERSION
from app.core.config import DEFAULT_VERSION, Settings, get_settings


def test_defaults_are_usable_without_env() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.app_version == PACKAGE_VERSION
    assert settings.app_host == "127.0.0.1"
    assert settings.app_port == 8000
    assert settings.log_level == "INFO"
    assert settings.database_path == "data/app.db"
    assert settings.local_llm_base_url == "http://127.0.0.1:8080/v1"
    assert settings.local_llm_model == "Qwen3.5-4B-Q4_K_M"
    assert settings.local_llm_timeout_seconds == 120.0
    assert settings.local_llm_max_tokens == 1024
    assert settings.local_llm_temperature == 0.7
    assert settings.local_llm_api_key == ""
    assert settings.deepseek_api_key == ""
    assert settings.deepseek_enabled is False


def test_env_variables_override_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_PORT", "9123")
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("LOCAL_LLM_MODEL", "Qwen3.5-4B-Q8_0")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key-not-real")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.app_port == 9123
    assert settings.log_level == "DEBUG"
    assert settings.local_llm_model == "Qwen3.5-4B-Q8_0"
    assert settings.deepseek_enabled is True


def test_invalid_log_level_is_rejected() -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, log_level="VERBOSE")  # type: ignore[call-arg]


def test_invalid_port_is_rejected() -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, app_port=0)  # type: ignore[call-arg]


def test_local_llm_env_overrides() -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        local_llm_timeout_seconds=30,
        local_llm_max_tokens=256,
        local_llm_temperature=0.2,
        local_llm_api_key="not-a-real-key",
    )

    assert settings.local_llm_timeout_seconds == 30
    assert settings.local_llm_max_tokens == 256
    assert settings.local_llm_temperature == 0.2
    assert settings.local_llm_api_key == "not-a-real-key"


@pytest.mark.parametrize(
    "overrides",
    [
        {"local_llm_timeout_seconds": 0},
        {"local_llm_timeout_seconds": 601},
        {"local_llm_max_tokens": 0},
        {"local_llm_max_tokens": 8193},
        {"local_llm_temperature": -0.1},
        {"local_llm_temperature": 2.1},
    ],
)
def test_invalid_local_llm_params_are_rejected(overrides: dict) -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


def test_cors_origins_parsing() -> None:
    assert Settings(_env_file=None).cors_origins_list == ["*"]  # type: ignore[call-arg]
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        cors_allow_origins="http://127.0.0.1:5500, http://localhost:5500",
    )
    assert settings.cors_origins_list == [
        "http://127.0.0.1:5500",
        "http://localhost:5500",
    ]


def test_settings_singleton_is_cached() -> None:
    get_settings.cache_clear()
    assert get_settings() is get_settings()
    get_settings.cache_clear()


# ---------------------------------------------------------------- 错题分析（V0.6.7）


def test_vision_and_mistake_defaults_are_usable() -> None:
    """新配置项的默认值就是"开箱即用"：视觉开启、阈值 0.6、图片 10 MB / 2 小时。"""
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.vision_enabled is True
    assert settings.vision_low_confidence_threshold == 0.6
    assert settings.mistake_image_dir == "data/mistake_images"
    assert settings.mistake_image_max_bytes == 10 * 1024 * 1024
    assert settings.mistake_image_ttl_seconds == 2 * 60 * 60


def test_vision_toggle_via_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """`VISION_ENABLED=false` 必须真的能关掉视觉能力（装配层按它选实现）。"""
    monkeypatch.setenv("VISION_ENABLED", "false")
    monkeypatch.setenv("VISION_LOW_CONFIDENCE_THRESHOLD", "0.75")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.vision_enabled is False
    assert settings.vision_low_confidence_threshold == 0.75


def test_mistake_image_path_resolves_relative_to_backend(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """相对路径按 `backend/` 解析（与 `database_path` 同一规矩），不许各猜各的。"""
    settings = Settings(_env_file=None, mistake_image_dir="data/mistake_images")  # type: ignore[call-arg]

    assert settings.mistake_image_path.is_absolute()
    assert settings.mistake_image_path.name == "mistake_images"


def test_blank_mistake_image_dir_is_rejected() -> None:
    """".env 里留空要**显式报错**，不能悄悄落回当前目录（与 database_path 同一规矩）。
    启动就炸好过跑到一半才发现图片全写错了地方。"""
    with pytest.raises(ValueError):
        Settings(_env_file=None, mistake_image_dir="  ")  # type: ignore[call-arg]


@pytest.mark.parametrize(
    "overrides",
    [
        {"vision_low_confidence_threshold": -0.1},
        {"vision_low_confidence_threshold": 1.1},
        {"mistake_image_max_bytes": 0},
        {"mistake_image_ttl_seconds": 59},  # 下限 60：太短的 TTL 没有意义
    ],
)
def test_invalid_vision_and_mistake_params_are_rejected(overrides: dict) -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


# ---------------------------------------------------------------- Model Router（V0.7）


def test_cloud_fallback_defaults_are_off() -> None:
    """V0.7 的云端兜底**默认关闭**：不配密钥/不开开关时行为与 V0.6 完全一致。"""
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.cloud_enabled is False
    assert settings.cloud_ready is False
    assert settings.deepseek_enabled is False
    assert settings.local_llm_enabled is True
    assert settings.cloud_base_url == "https://api.deepseek.com/v1"
    assert settings.cloud_model == "deepseek-chat"
    assert settings.cloud_vision_model == ""  # 未配置 = 云端不支持图片
    assert settings.cloud_timeout_seconds == 60.0
    assert settings.cloud_max_retries == 1
    assert settings.cloud_daily_call_limit == 200


def test_cloud_ready_requires_both_switch_and_key() -> None:
    """`cloud_ready` = 开关打开 **且** 密钥就位——只满足一个都不算。"""
    both = Settings(
        _env_file=None,  # type: ignore[call-arg]
        cloud_enabled=True,
        deepseek_api_key="sk-test-not-real",
    )
    assert both.cloud_ready is True

    switch_only = Settings(_env_file=None, cloud_enabled=True)  # type: ignore[call-arg]
    assert switch_only.cloud_ready is False

    key_only = Settings(  # type: ignore[call-arg]
        _env_file=None, deepseek_api_key="sk-test-not-real"
    )
    assert key_only.cloud_ready is False


def test_cloud_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLOUD_ENABLED", "true")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("CLOUD_VISION_MODEL", "qwen-vl-max")
    monkeypatch.setenv("CLOUD_MAX_RETRIES", "3")
    monkeypatch.setenv("LOCAL_LLM_ENABLED", "false")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.cloud_enabled is True
    assert settings.cloud_vision_model == "qwen-vl-max"
    assert settings.cloud_max_retries == 3
    assert settings.local_llm_enabled is False
    assert settings.cloud_ready is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"cloud_timeout_seconds": 0},
        {"cloud_timeout_seconds": 601},
        {"cloud_max_retries": -1},
        {"cloud_max_retries": 6},
        {"cloud_daily_call_limit": -1},
    ],
)
def test_invalid_cloud_params_are_rejected(overrides: dict) -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


def test_version_has_a_single_source_of_truth() -> None:
    """版本号只能写在 `app/__init__.py`：配置层必须复用它，不许各写一份。

    两处各写一份的结果就是「升了包版本，`/api/health` 还报旧号」。
    """
    assert DEFAULT_VERSION == PACKAGE_VERSION
    assert Settings(_env_file=None).app_version == PACKAGE_VERSION  # type: ignore[call-arg]
