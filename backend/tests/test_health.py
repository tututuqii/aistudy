"""健康检查接口自动测试。"""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["version"] == "0.1.0"
    assert payload["service"] == "ai-study-companion"


def test_health_is_json(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.headers["content-type"].startswith("application/json")


def test_health_exposes_request_id(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.headers.get("X-Request-ID")
    assert len(response.headers["X-Request-ID"]) == 16
