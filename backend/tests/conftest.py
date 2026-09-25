"""pytest 全局配置。

两条硬约束：

1. 自动测试**不得**依赖真实模型、真实网络或真实 API Key；
2. 每个用例一个**独立的临时数据库**——V0.4 起聊天会写 SQLite，
   如果所有用例共用一个文件，用例之间会互相污染（消息条数、Session 状态都会串）。
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import Settings, get_settings  # noqa: E402
from app.db.repository import Repository  # noqa: E402
from app.main import create_app  # noqa: E402


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """`real_model` 标记的测试**默认跳过**，不许混进普通 CI（V0.6.8 spec）。

    只有显式设 `RUN_REAL_MODEL_TESTS=1`（且本机 8080 有 llama-server）才运行；
    那些测试内部还会再探活一次，连不上就跳过并说明原因。
    """
    if os.getenv("RUN_REAL_MODEL_TESTS") == "1":
        return
    skip_real_model = pytest.mark.skip(
        reason="真实模型质量测试默认不跑：设 RUN_REAL_MODEL_TESTS=1 启用（V0.6.8）"
    )
    for item in items:
        if "real_model" in item.keywords:
            item.add_marker(skip_real_model)


#: 测试用的家长密码。**只出现在测试里**：它经 `ADMIN_PASSWORD` 走的是
#: "环境变量引导"那条真实通道（启动时哈希入库），所以登录限速、令牌校验、
#: 改动作废这些行为在测试里与生产走的是同一段代码。
TEST_ADMIN_PASSWORD = "test-admin-password-2026"


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    """测试专用配置：显式传入，不读取开发者的真实 .env，数据库落在 tmp_path。"""
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_host="127.0.0.1",
        app_port=8000,
        log_level="WARNING",
        database_path=str(tmp_path / "test.db"),
        local_llm_base_url="http://127.0.0.1:8080/v1",
        local_llm_model="Qwen3.5-4B-Q4_K_M",
        deepseek_api_key="",
        cors_allow_origins="*",
        # 错题图片也落在 tmp_path：默认值是仓库内的 data/，跑一次测试就会
        # 在工作区留下一堆图片。测试不该改动工作区。
        mistake_image_dir=str(tmp_path / "mistake_images"),
        # V1.0：备份目录同样落 tmp，且**不启动后台循环**——测试要备份时
        # 自己调 `POST /api/admin/backups` 或直接构造 `BackupStore`。
        backup_dir=str(tmp_path / "backups"),
        backup_enabled=False,
        # V1.0：家长后台默认要求登录。密码经 ADMIN_PASSWORD 这条真实引导
        # 通道进入（哈希后入库），测试再用它换令牌。
        admin_password=TEST_ADMIN_PASSWORD,
    )


@pytest.fixture()
def app(test_settings: Settings) -> Iterator[FastAPI]:
    """不带网络访问的应用实例（lifespan 未启动，数据库由依赖按需初始化）。"""
    get_settings.cache_clear()
    application = create_app(test_settings)
    yield application
    get_settings.cache_clear()


@pytest.fixture()
def client(app: FastAPI) -> Iterator[TestClient]:
    """不访问网络的 TestClient（进入上下文，lifespan 会跑，数据库会初始化）。"""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def repository(client: TestClient) -> Repository:
    """当前用例的数据仓库，用于直接断言落库结果。"""
    return client.app.state.repository


@pytest.fixture()
def make_client(test_settings: Settings) -> Callable[[Settings | None], TestClient]:
    """构造额外应用实例的工厂，用来模拟「后端重启」。

    同一个 `database_path` 上新建一个应用，等价于进程重启后重新连上同一个库。
    用法必须是 `with make_client() as c:` —— 只有进入上下文，lifespan 才会执行。
    """

    def _make(settings: Settings | None = None) -> TestClient:
        get_settings.cache_clear()
        return TestClient(create_app(settings or test_settings))

    return _make


@pytest.fixture()
def student_headers() -> Callable[..., dict[str, str]]:
    """构造带学生标识的请求头。"""

    def _headers(student_id: str = "stu-test0001") -> dict[str, str]:
        return {"X-Student-Id": student_id}

    return _headers


@pytest.fixture()
def admin_token(client: TestClient) -> str:
    """登录一次家长后台，换一枚**真实**令牌（V1.0 起后台全部接口都要它）。

    走的是真实的登录路由，不是 `dependency_overrides`：家长权限这一版的验收
    点就是"令牌从哪来、过期与限速怎么表现"，覆盖依赖会让这些测试变成空转。
    """
    response = client.post(
        "/api/admin/login", json={"password": TEST_ADMIN_PASSWORD}
    )
    assert response.status_code == 200, response.text
    return response.json()["token"]


@pytest.fixture()
def admin_headers(admin_token: str) -> dict[str, str]:
    """家长身份请求头（读后台数据用）。"""
    return {"X-Admin-Token": admin_token}
