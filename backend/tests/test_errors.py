"""统一错误响应结构自动测试。"""

from __future__ import annotations

from fastapi.testclient import TestClient


def _assert_error_shape(payload: dict) -> None:
    assert set(payload.keys()) == {"error"}
    error = payload["error"]
    assert set(error.keys()) == {"code", "message", "details", "request_id"}
    assert isinstance(error["code"], str) and error["code"]
    assert isinstance(error["message"], str) and error["message"]
    assert isinstance(error["request_id"], str) and error["request_id"]


def test_unknown_route_returns_unified_error(client: TestClient) -> None:
    response = client.get("/api/not-exist")

    assert response.status_code == 404
    _assert_error_shape(response.json())
    assert response.json()["error"]["code"] == "not_found"


def test_method_not_allowed_returns_unified_error(client: TestClient) -> None:
    response = client.post("/api/health")

    assert response.status_code == 405
    _assert_error_shape(response.json())
    assert response.json()["error"]["code"] == "method_not_allowed"


def test_error_response_carries_request_id_header(client: TestClient) -> None:
    response = client.get("/api/not-exist")

    assert response.headers["X-Request-ID"] == response.json()["error"]["request_id"]


def test_incoming_request_id_is_reused(client: TestClient) -> None:
    response = client.get("/api/health", headers={"X-Request-ID": "abcd1234efgh5678"})

    assert response.headers["X-Request-ID"] == "abcd1234efgh5678"
