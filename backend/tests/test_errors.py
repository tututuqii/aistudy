"""统一错误响应结构自动测试。"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.core.errors import REDACTED, sanitize_validation_errors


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


# ------------------------------------------------------- 422 的凭据脱敏（D-02）


def error_item(loc, *, msg="坏了", input_=None, **extra):
    item = {"type": "value_error", "loc": list(loc), "msg": msg}
    if "no_input" not in extra:
        item["input"] = input_
    item.update(extra)
    return item


def test_sensitive_field_input_and_ctx_are_redacted() -> None:
    """密码这类字段：值不给，但 `type` / `msg` / `loc` 全部留着可诊断。"""
    secret = "zhumima-bude-huixian-2026"
    cleaned = sanitize_validation_errors(
        [
            error_item(
                ("body", "password"),
                msg="String should have at most 128 characters",
                input_=secret * 8,
                ctx={"error": str(secret), "max_length": 128},
            )
        ]
    )

    assert cleaned[0]["input"] == REDACTED
    assert "ctx" not in cleaned[0], "ctx 里也可能躺着原文"
    assert cleaned[0]["msg"] == "String should have at most 128 characters"
    assert cleaned[0]["loc"] == ["body", "password"]
    assert secret not in json.dumps(cleaned, ensure_ascii=False)


def test_custom_validator_message_is_scrubbed_too() -> None:
    """自定义校验器常把原值拼进 `msg`——只删 `input` 不够，`msg` 也要洗。"""
    secret = "abc123verysecret"
    cleaned = sanitize_validation_errors(
        [error_item(("body", "password"), msg=f"Value error, {secret} 不能用", input_=secret)]
    )

    assert secret not in cleaned[0]["msg"]
    assert REDACTED in cleaned[0]["msg"]


def test_sensitive_names_are_matched_loosely() -> None:
    """`api_key` / `API-KEY` / `ApiKey` 是同一个字段：比较时去掉分隔符与大小写。"""
    for loc in (
        ("body", "api_key"),
        ("body", "API-KEY"),
        ("body", "ApiKey"),
        ("body", "token"),
        ("body", "new_password"),
        ("body", "authorization"),
    ):
        cleaned = sanitize_validation_errors([error_item(loc, input_="super-secret-value")])
        assert cleaned[0]["input"] == REDACTED, loc


def test_body_level_errors_mask_sensitive_keys_inside_the_whole_body() -> None:
    """缺字段 / 多余字段这类**整个 body** 的错误，`input` 就是那一份请求体。"""
    secret = "zhumima-bude-huixian-2026"
    cleaned = sanitize_validation_errors(
        [
            error_item(
                ("body",),
                msg="Extra inputs are not permitted",
                input_={"password": secret, "remember": True, "nested": [{"token": secret}]},
            )
        ]
    )

    body = cleaned[0]["input"]
    assert body["password"] == REDACTED
    assert body["nested"][0]["token"] == REDACTED
    assert body["remember"] is True, "非敏感的要留着，别把诊断一起丢掉"
    assert secret not in json.dumps(cleaned, ensure_ascii=False)


def test_body_level_raw_text_that_looks_like_credentials_is_dropped() -> None:
    """JSON 解析失败时 `input` 可能是原始文本，看不清字段——含凭据字样就整条不给。"""
    cleaned = sanitize_validation_errors(
        [error_item(("body", 13), msg="JSON decode error", input_='{"password": "abc"')]
    )

    assert cleaned[0]["input"] == REDACTED


def test_non_sensitive_fields_keep_their_input() -> None:
    """脱敏不是"把所有 details 抹平"：普通字段照样报出提交值。"""
    cleaned = sanitize_validation_errors(
        [error_item(("body", "subject"), msg="Input should be a valid string", input_=12345)]
    )

    assert cleaned[0]["input"] == 12345
    assert cleaned[0]["msg"] == "Input should be a valid string"


def test_query_and_header_params_are_covered_too() -> None:
    cleaned = sanitize_validation_errors(
        [error_item(("header", "X-Admin-Token"), input_="tok-secret-secret")]
    )

    assert cleaned[0]["input"] == REDACTED


def test_validation_response_shape_is_unchanged(client: TestClient) -> None:
    """脱敏之后仍然是一条正常的统一错误响应（结构、request_id 都不变）。"""
    response = client.post("/api/chat", json={})

    assert response.status_code == 422
    _assert_error_shape(response.json())
    assert response.json()["error"]["code"] == "validation_error"
    assert response.json()["error"]["details"], "details 不能被抹成空，否则没法诊断"

