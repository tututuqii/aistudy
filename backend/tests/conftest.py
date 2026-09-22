"""pytest 全局配置。

自动测试不得依赖真实模型、真实网络或真实 API Key。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import Settings, get_settings  # noqa: E402
from app.main import create_app  # noqa: E402


@pytest.fixture(scope="session")
def test_settings(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    """测试专用配置：显式传入，不读取开发者的真实 .env。"""
    tmp_dir = tmp_path_factory.mktemp("ai-study")
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_host="127.0.0.1",
        app_port=8000,
        log_level="WARNING",
        database_path=str(tmp_dir / "test.db"),
        local_llm_base_url="http://127.0.0.1:8080/v1",
        local_llm_model="Qwen3.5-4B-Q4_K_M",
        deepseek_api_key="",
        cors_allow_origins="*",
    )


@pytest.fixture()
def client(test_settings: Settings) -> TestClient:
    """不访问网络的 TestClient。"""
    get_settings.cache_clear()
    app = create_app(test_settings)
    with TestClient(app) as test_client:
        yield test_client
    get_settings.cache_clear()
