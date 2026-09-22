"""健康检查接口自动测试。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app import __version__


def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    # 只与包版本比较，不在测试里再抄一遍数字（升版时才不用改两处）
    assert payload["version"] == __version__
    assert payload["service"] == "ai-study-companion"


def test_health_is_json(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.headers["content-type"].startswith("application/json")


def test_health_exposes_request_id(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.headers.get("X-Request-ID")
    assert len(response.headers["X-Request-ID"]) == 16
