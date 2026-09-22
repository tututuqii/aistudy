"""前端同源托管自动测试。

后端把 `frontend/` 挂在根路径，浏览器从 8000 端口打开页面即为同源请求，
不再涉及跨域，可绕开浏览器扩展 / 安全软件对 localhost 跨端口请求的拦截。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.main import create_app


def test_root_serves_frontend_page(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "AI 学习助手" in response.text


def test_static_assets_are_served(client: TestClient) -> None:
    for path in ("/styles.css", "/app.js"):
        response = client.get(path)
        assert response.status_code == 200, path


def test_api_still_wins_over_static_mount(client: TestClient) -> None:
    """静态挂载不能遮住 /api/* 与 /docs。"""
    assert client.get("/api/health").status_code == 200
    assert client.get("/docs").status_code == 200


def test_unknown_static_path_returns_unified_error(client: TestClient) -> None:
    response = client.get("/no-such-page.html")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_static_mount_does_not_swallow_api_prefix(client: TestClient) -> None:
    """静态挂载不得把「路径存在、方法不对」的 /api 请求变成 404。"""
    response = client.get("/api/chat")

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


def test_unknown_api_path_returns_unified_error(client: TestClient) -> None:
    response = client.get("/api/definitely-not-a-route")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_unified_404_still_works_when_frontend_disabled(
    test_settings: Settings,
) -> None:
    """关掉静态托管后，未匹配路径仍必须是统一错误结构，而不是 Starlette 纯文本 404。"""
    settings = test_settings.model_copy(update={"serve_frontend": False})
    get_settings.cache_clear()
    app = create_app(settings)
    try:
        with TestClient(app) as client:
            response = client.get("/no-such-page")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"
        assert response.headers["X-Request-ID"]
    finally:
        get_settings.cache_clear()


def test_frontend_can_be_disabled(test_settings: Settings) -> None:
    """关掉静态托管后，根路径回到统一 404 结构（只提供 API 的部署方式）。"""
    settings = test_settings.model_copy(update={"serve_frontend": False})
    get_settings.cache_clear()
    app = create_app(settings)
    try:
        with TestClient(app) as client:
            response = client.get("/")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"
    finally:
        get_settings.cache_clear()


def test_frontend_path_defaults_to_repo_frontend(test_settings: Settings) -> None:
    """未配置 FRONTEND_DIR 时，自动定位到仓库根下的 frontend/。"""
    path = test_settings.frontend_path

    assert path.name == "frontend"
    assert (path / "index.html").is_file()


def test_frontend_path_honours_explicit_config(test_settings: Settings) -> None:
    settings = test_settings.model_copy(update={"frontend_dir": "."})

    assert settings.frontend_path.is_absolute()
    assert settings.frontend_path.name != "frontend"
